"""Flask web application and API."""
import os
from dotenv import load_dotenv
import logging
from flask import Flask, render_template, jsonify, request
from datetime import datetime

# Load environment variables from .env
load_dotenv()
from database import db
from hotel_api import api
from automation import automation
import threading
import time
import json

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

app = Flask(__name__, template_folder="templates", static_folder="static")

# Background worker thread
worker_thread = None
worker_running = False


def start_automation_worker():
    """Start background automation worker."""
    global worker_running
    worker_running = True

    def worker():
        logger.info("Automation worker started")
        while worker_running:
            try:
                automation.run_cycle()
            except Exception as e:
                logger.error(f"Worker error: {e}", exc_info=True)
            time.sleep(5)  # Run every 5 seconds

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return thread


@app.before_request
def setup():
    """Keep the worker alive if the development server reloads it."""
    global worker_thread
    if worker_thread is None or not worker_thread.is_alive():
        worker_thread = start_automation_worker()


@app.route("/")
def dashboard():
    """Dashboard homepage."""
    return render_template("dashboard.html")


@app.route("/api/status")
def get_status():
    """Get current system status."""
    try:
        status = api.get_status()
        if not status:
            return jsonify({
                "error": "Cannot connect to API",
                "simulation_active": api.simulation_active
            }), 503

        # Get room statistics
        room_stats = db.execute("""
            SELECT 
                occupancy_status,
                cleanliness_status,
                maintenance_status,
                COUNT(*) as count
            FROM rooms
            GROUP BY occupancy_status, cleanliness_status, maintenance_status
        """)

        # Get cleaning queue
        cleaning_queue = db.execute("""
            SELECT COUNT(*) as count FROM cleaning_jobs WHERE status = 'pending'
        """)

        # Get repair queue
        repair_queue = db.execute("""
            SELECT COUNT(*) as count FROM repair_jobs WHERE status = 'pending'
        """)

        # Get staff status
        cleaner_busy = db.execute("""
            SELECT COUNT(DISTINCT staff_number) as count FROM staff_assignments
            WHERE staff_role = 'cleaner' AND status = 'working'
        """)

        repair_busy = db.execute("""
            SELECT COUNT(*) as count FROM staff_assignments
            WHERE staff_role = 'technician' AND status = 'working'
        """)

        return jsonify({
            "hotel_time": status.get("hotel_time"),
            "simulation_active": api.simulation_active,
            "room_count": status.get("room_count", 20),
            "room_stats": [dict(r) for r in room_stats],
            "cleaning_queue_size": cleaning_queue[0][0] if cleaning_queue else 0,
            "repair_queue_size": repair_queue[0][0] if repair_queue else 0,
            "cleaners_busy": cleaner_busy[0][0] if cleaner_busy else 0,
            "cleaners_total": 2,
            "technician_busy": repair_busy[0][0] if repair_busy else 0,
            "technician_total": 1,
            "api_connected": True,
            "data_stale": not api.simulation_active,
        })
    except Exception as e:
        logger.error(f"Error in get_status: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/rooms")
def get_rooms():
    """Get all rooms with current status."""
    try:
        rooms = db.execute("SELECT * FROM rooms ORDER BY id")
        return jsonify({
            "rooms": [dict(r) for r in rooms]
        })
    except Exception as e:
        logger.error(f"Error in get_rooms: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/bookings")
def get_bookings():
    """Get all bookings."""
    try:
        bookings = db.execute("""
            SELECT * FROM bookings ORDER BY COALESCE(arrival_time, created_at) DESC
        """)
        return jsonify({
            "bookings": [dict(r) for r in bookings]
        })
    except Exception as e:
        logger.error(f"Error in get_bookings: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/jobs/cleaning")
def get_cleaning_jobs():
    """Get cleaning jobs queue."""
    try:
        jobs = db.execute("""
            SELECT * FROM cleaning_jobs ORDER BY priority DESC, created_at ASC
        """)
        return jsonify({
            "jobs": [dict(r) for r in jobs]
        })
    except Exception as e:
        logger.error(f"Error in get_cleaning_jobs: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/jobs/repair")
def get_repair_jobs():
    """Get repair jobs queue."""
    try:
        jobs = db.execute("""
            SELECT * FROM repair_jobs ORDER BY priority DESC, created_at ASC
        """)
        return jsonify({
            "jobs": [dict(r) for r in jobs]
        })
    except Exception as e:
        logger.error(f"Error in get_repair_jobs: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/messages")
def get_messages():
    """Get guest messages."""
    try:
        messages = db.execute("""
            SELECT * FROM guest_messages ORDER BY COALESCE(received_at, created_at) DESC
        """)
        return jsonify({
            "messages": [dict(r) for r in messages]
        })
    except Exception as e:
        logger.error(f"Error in get_messages: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/inspections")
def get_inspection_holds():
    """Get inspection holds."""
    try:
        holds = db.execute("""
            SELECT * FROM inspection_holds ORDER BY created_at DESC
        """)
        return jsonify({
            "holds": [dict(r) for r in holds]
        })
    except Exception as e:
        logger.error(f"Error in get_inspection_holds: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/test-connection", methods=["POST"])
def test_connection():
    """Test API connection."""
    try:
        status = api.get_status()
        if status:
            return jsonify({
                "connected": True,
                "message": "API connection successful",
                "hotel_time": status.get("hotel_time")
            })
        else:
            return jsonify({
                "connected": False,
                "message": "API connection failed",
                "simulation_active": api.simulation_active
            }), 503
    except Exception as e:
        return jsonify({
            "connected": False,
            "message": f"Error: {str(e)}"
        }), 500




@app.route("/api/activity")
def get_activity():
    """Get recent activity log."""
    try:
        from activity_log import activity_log
        limit = request.args.get('limit', 100, type=int)
        activities = activity_log.get_recent(limit)
        return jsonify({
            "activities": activities,
            "total": len(activities),
            "timestamp": datetime.utcnow().isoformat()
        })
    except Exception as e:
        logger.error(f"Error getting activity: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/connection-status")
def get_connection_status():
    """Get current connection status."""
    try:
        status = api.get_connection_status()
        return jsonify(status)
    except Exception as e:
        logger.error(f"Error getting connection status: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/dashboard")
def get_dashboard():
    """Return one consistent snapshot for the single-page dashboard."""
    try:
        status = api.get_status()
        if not status:
            return jsonify({
                "api_connected": False,
                "simulation_active": api.simulation_active,
                "connection": api.get_connection_status(),
                "error": "Live API unavailable",
            }), 503

        def rows(query):
            return [dict(row) for row in db.execute(query)]

        rooms = rows("SELECT * FROM rooms ORDER BY floor, id")
        cleaning_jobs = rows("SELECT * FROM cleaning_jobs ORDER BY deadline, created_at")
        active_cleaning = {
            job["room_id"]: job for job in cleaning_jobs
            if job["status"] in ("pending", "in_progress")
        }
        for room in rooms:
            job = active_cleaning.get(room["id"])
            room["cleaning_status"] = job["status"] if job else None
            room["cleaning_job_id"] = job["id"] if job else None
            room["cleaner_assigned"] = job["assigned_to"] if job else None
        bookings = rows(
            "SELECT * FROM bookings ORDER BY COALESCE(arrival_time, created_at) DESC"
        )
        waiting_bookings = [
            booking for booking in bookings
            if booking["assigned_room"] is None
            and booking["status"] not in ("checked_out", "completed", "cancelled", "lost")
        ]
        rooms_by_id = {room["id"]: room for room in rooms}
        lift_limit = db.execute_one("SELECT value FROM run_state WHERE key = 'lift_max_floor'")
        for booking in bookings:
            room = rooms_by_id.get(booking["assigned_room"])
            if not room or booking["status"] in ("checked_out", "completed", "cancelled", "lost"):
                continue
            inaccessible = automation.requires_step_free(
                booking["accessibility_required"], booking["special_requests"] or ""
            ) and room["floor"] != 1
            lift_blocked = (
                lift_limit and booking["children"] and room["floor"] > int(lift_limit["value"])
            )
            min_floor, max_floor = automation.requested_floor_bounds(booking["special_requests"] or "")
            floor_mismatch = (
                (min_floor is not None and room["floor"] < min_floor)
                or (max_floor is not None and room["floor"] > max_floor)
            )
            if inaccessible or lift_blocked or floor_mismatch:
                waiting_bookings.append(booking)
        known_booking_ids = {booking["id"] for booking in bookings}
        waiting_bookings.extend(
            {
                "id": pending["booking_id"],
                "status": "waiting",
                "arrival_time": pending["received_at"],
                "assigned_room": None,
                "room_type": None,
                "guest_name": None,
                "special_requests": None,
                "accessibility_required": None,
            }
            for pending in rows("SELECT * FROM pending_arrivals")
            if pending["booking_id"] not in known_booking_ids
        )

        return jsonify({
            "status": {
                "hotel_time": status.get("hotel_time"),
                "finished": status.get("finished", False),
                "simulation_active": api.simulation_active,
                "api_connected": True,
                "data_stale": not api.simulation_active,
                "connection": api.get_connection_status(),
            },
            "rooms": rooms,
            "bookings": bookings,
            "waiting_bookings": waiting_bookings,
            "cleaning_jobs": cleaning_jobs,
            "repair_jobs": rows("SELECT * FROM repair_jobs ORDER BY deadline, created_at"),
            "messages": rows("SELECT * FROM guest_messages ORDER BY COALESCE(received_at, created_at) DESC"),
            "inspections": rows("SELECT * FROM inspection_holds ORDER BY created_at DESC"),
            "activity": [dict(row) for row in db.execute(
                "SELECT * FROM activity_log ORDER BY timestamp DESC LIMIT 100"
            )],
        })
    except Exception as exc:
        logger.error("Dashboard snapshot failed: %s", exc, exc_info=True)
        return jsonify({"error": str(exc)}), 500


if __name__ == "__main__":
    # Start automation independently of browser traffic so deadlines are
    # handled while the dashboard is closed.
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        worker_thread = start_automation_worker()
    app.run(debug=True, host="0.0.0.0", port=5000)
