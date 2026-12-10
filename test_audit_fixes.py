"""Focused regression tests for the audit fixes."""
from pathlib import Path
from unittest.mock import Mock

from automation import (
    ARRIVAL_WAIT_TIMEOUT,
    CLEANING_DEADLINE,
    REPAIR_DEADLINE,
    REPLY_DEADLINE,
    SAFETY_REPLY_DEADLINE,
    HotelAutomation,
)
import automation as automation_module
import hotel_api as hotel_api_module
from database import Database
from hotel_api import HotelAPI


def test_deadlines_are_hotel_minutes():
    assert (ARRIVAL_WAIT_TIMEOUT, CLEANING_DEADLINE, REPAIR_DEADLINE) == (30, 240, 120)
    assert (REPLY_DEADLINE, SAFETY_REPLY_DEADLINE) == (120, 30)


def test_existing_schema_migrates_legacy_message_columns():
    database = Database(":memory:")
    columns = {row[1] for row in database.execute("PRAGMA table_info(guest_messages)")}
    assert {
        "message_id", "text", "content", "received_at", "created_at",
        "reply_text", "reply_topics", "api_result",
    } <= columns


def test_new_hotel_day_clears_previous_run_state(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "101", "floor": 1, "room_type": "single",
        "occupancy_status": "vacant", "cleanliness_status": "dirty",
        "maintenance_status": "working", "last_updated": "old",
    })
    database.insert("run_state", {"key": "last_hotel_time", "value": "1320"})
    database.insert("run_state", {"key": "finished", "value": "1"})
    monkeypatch.setattr(automation_module, "db", database)
    monkeypatch.setattr(automation_module, "activity_log", None)
    engine = automation_module.HotelAutomation()
    engine.last_event_id = 56
    engine.prepare_simulation_run(360, False)
    assert database.execute("SELECT * FROM rooms") == []
    assert database.execute_one("SELECT last_event_id FROM api_events_cursor")[0] == 0
    assert engine.last_event_id == 0


def test_time_rollback_clears_stale_inspection_holds(monkeypatch):
    database = Database(":memory:")
    database.insert("run_state", {"key": "last_hotel_time", "value": "900"})
    database.insert("run_state", {"key": "finished", "value": "0"})
    database.insert("rooms", {
        "id": "302", "floor": 3, "room_type": "double",
        "occupancy_status": "vacant", "cleanliness_status": "clean",
        "maintenance_status": "working", "inspection_hold": 1,
    })
    database.insert("inspection_holds", {
        "id": "hold-1", "room_id": "302", "status": "pending",
    })
    monkeypatch.setattr(automation_module, "db", database)

    automation_module.HotelAutomation().prepare_simulation_run(360, False)

    assert database.execute("SELECT * FROM rooms") == []
    assert database.execute("SELECT * FROM inspection_holds") == []


def test_completed_inspection_releases_room_hold(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "302", "floor": 3, "room_type": "double",
        "occupancy_status": "vacant", "cleanliness_status": "clean",
        "maintenance_status": "working", "inspection_hold": 1,
    })
    database.insert("inspection_holds", {
        "id": "hold-1", "room_id": "302", "status": "pending",
    })
    monkeypatch.setattr(automation_module, "db", database)

    automation_module.HotelAutomation().on_inspection_completed(
        {"room": "302"}, 900
    )

    room = database.execute_one(
        "SELECT inspection_hold FROM rooms WHERE id = ?", ("302",)
    )
    assert room["inspection_hold"] == 0


def test_dirty_vacant_rooms_recover_missing_cleaning_jobs(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "401", "floor": 4, "room_type": "single",
        "occupancy_status": "vacant", "cleanliness_status": "dirty",
        "maintenance_status": "working",
    })
    database.insert("rooms", {
        "id": "402", "floor": 4, "room_type": "single",
        "occupancy_status": "occupied", "cleanliness_status": "dirty",
        "maintenance_status": "working",
    })
    monkeypatch.setattr(automation_module, "db", database)

    automation_module.HotelAutomation().handle_checkouts(720)

    jobs = database.execute(
        "SELECT room_id, status FROM cleaning_jobs ORDER BY room_id"
    )
    assert [(job["room_id"], job["status"]) for job in jobs] == [("401", "pending")]


def test_cleaning_dispatch_skips_blocked_job_and_uses_next_room(monkeypatch):
    database = Database(":memory:")
    for room_id, occupancy in (("101", "occupied"), ("102", "vacant")):
        database.insert("rooms", {
            "id": room_id, "floor": 1, "room_type": "single",
            "occupancy_status": occupancy, "cleanliness_status": "dirty",
            "maintenance_status": "working",
        })
    database.insert("bookings", {
        "id": "B1", "room_type": "single", "status": "in_house",
        "assigned_room": "101",
    })
    for room_id in ("101", "102"):
        database.insert("cleaning_jobs", {
            "id": f"clean-{room_id}", "room_id": room_id, "status": "pending",
            "priority": "normal", "deadline": "100",
        })
    monkeypatch.setattr(automation_module, "db", database)
    monkeypatch.setattr(automation_module.api, "mark_room_clean", lambda room: {"ok": True})

    automation_module.HotelAutomation().dispatch_cleaning(720)

    assert database.execute_one(
        "SELECT status FROM cleaning_jobs WHERE room_id='102'"
    )["status"] == "in_progress"
    assert database.execute_one(
        "SELECT status FROM cleaning_jobs WHERE room_id='101'"
    )["status"] == "pending"


def test_arrival_retry_reassigns_active_unassigned_bookings(monkeypatch):
    database = Database(":memory:")
    database.insert("bookings", {
        "id": "B1", "room_type": "single", "status": "in_house",
    })
    monkeypatch.setattr(automation_module, "db", database)
    engine = automation_module.HotelAutomation()
    attempts = []
    monkeypatch.setattr(
        engine, "assign_booking",
        lambda booking_id: attempts.append(booking_id) or True,
    )

    engine.handle_arrivals(720)

    assert attempts == ["B1"]


def test_arrival_retry_refreshes_stale_room_snapshot(monkeypatch):
    database = Database(":memory:")
    database.insert("bookings", {
        "id": "B1", "room_type": "single", "status": "in_house",
    })
    monkeypatch.setattr(automation_module, "db", database)
    engine = automation_module.HotelAutomation()
    attempts = []
    refreshes = []

    def assign(booking_id):
        attempts.append(booking_id)
        return len(attempts) == 2

    monkeypatch.setattr(engine, "assign_booking", assign)
    monkeypatch.setattr(engine, "sync_rooms", lambda: refreshes.append(True))

    engine.handle_arrivals(720)

    assert attempts == ["B1", "B1"]
    assert refreshes == [True]


def test_room_planner_excludes_rooms_reserved_by_other_bookings(monkeypatch):
    database = Database(":memory:")
    for room_id in ("101", "102"):
        database.insert("rooms", {
            "id": room_id, "floor": 1, "room_type": "single",
            "occupancy_status": "vacant", "cleanliness_status": "clean",
            "maintenance_status": "working",
        })
    database.insert("bookings", {
        "id": "B1", "room_type": "single", "status": "confirmed",
        "assigned_room": "101",
    })
    monkeypatch.setattr(automation_module, "db", database)
    room = automation_module.HotelAutomation().find_suitable_room("single", False)
    assert room["id"] == "102"


def test_room_planner_excludes_rooms_with_active_cleaning(monkeypatch):
    database = Database(":memory:")
    for room_id in ("101", "102"):
        database.insert("rooms", {
            "id": room_id, "floor": 1, "room_type": "single",
            "occupancy_status": "vacant", "cleanliness_status": "clean",
            "maintenance_status": "working",
        })
    database.insert("cleaning_jobs", {
        "id": "clean-1", "room_id": "101", "status": "in_progress",
    })
    monkeypatch.setattr(automation_module, "db", database)

    room = automation_module.HotelAutomation().find_suitable_room("single", False)

    assert room["id"] == "102"


def test_room_planner_honors_requested_floor_range(monkeypatch):
    database = Database(":memory:")
    for room_id, floor in (("201", 2), ("301", 3)):
        database.insert("rooms", {
            "id": room_id, "floor": floor, "room_type": "single",
            "occupancy_status": "vacant", "cleanliness_status": "clean",
            "maintenance_status": "working",
        })
    monkeypatch.setattr(automation_module, "db", database)

    room = automation_module.HotelAutomation().find_suitable_room(
        "single", False, "Street noise; floor 3 or higher."
    )

    assert room["id"] == "301"


def test_api_booking_validation_accepts_raw_booking_shape(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "201", "floor": 2, "room_type": "single",
        "occupancy_status": "vacant", "cleanliness_status": "clean",
        "maintenance_status": "working",
    })
    monkeypatch.setattr(automation_module, "db", database)

    assert automation_module.HotelAutomation().room_meets_requirements(
        "201",
        {
            "step_free": False,
            "comment": "Quiet room, floor 2 or higher.",
        },
    )


def test_booking_snapshot_does_not_erase_recent_assignment(monkeypatch):
    database = Database(":memory:")
    database.insert("bookings", {
        "id": "B1", "room_type": "single", "status": "confirmed",
        "assigned_room": "101",
    })
    monkeypatch.setattr(automation_module, "db", database)
    monkeypatch.setattr(
        automation_module.api,
        "get_bookings",
        lambda: [{
            "booking_id": "B1", "guest": "Guest", "room_type": "single",
            "status": "confirmed", "room": None,
        }],
    )

    automation_module.HotelAutomation().sync_bookings()

    booking = database.execute_one(
        "SELECT assigned_room FROM bookings WHERE id = ?", ("B1",)
    )
    assert booking["assigned_room"] == "101"


def test_arrival_event_can_assign_before_booking_snapshot(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "101", "floor": 1, "room_type": "single",
        "occupancy_status": "vacant", "cleanliness_status": "clean",
        "maintenance_status": "working", "inspection_hold": 0,
    })
    monkeypatch.setattr(automation_module, "db", database)
    monkeypatch.setattr(automation_module.api, "assign_room", lambda booking_id, room: {"ok": True})
    engine = automation_module.HotelAutomation()
    monkeypatch.setattr(engine, "sync_bookings", lambda: None)

    engine.on_guest_arrived({
        "booking_id": "B-ARRIVED",
        "guest": "Bella Khan",
        "room_type": "single",
        "step_free": False,
    }, 851)

    booking = database.execute_one(
        "SELECT guest_name, assigned_room FROM bookings WHERE id = ?",
        ("B-ARRIVED",),
    )
    assert booking["guest_name"] == "Bella Khan"
    assert booking["assigned_room"] == "101"


def test_arrival_without_booking_snapshot_is_retried(monkeypatch):
    database = Database(":memory:")
    monkeypatch.setattr(automation_module, "db", database)
    engine = automation_module.HotelAutomation()
    monkeypatch.setattr(engine, "sync_bookings", lambda: None)

    engine.on_guest_arrived({"booking_id": "B-PENDING"}, 851)

    assert database.execute_one(
        "SELECT booking_id FROM pending_arrivals WHERE booking_id = ?",
        ("B-PENDING",),
    )

    database.insert("rooms", {
        "id": "101", "floor": 1, "room_type": "single",
        "occupancy_status": "vacant", "cleanliness_status": "clean",
        "maintenance_status": "working", "inspection_hold": 0,
    })
    database.insert("bookings", {
        "id": "B-PENDING", "guest_name": "Guest", "room_type": "single",
        "status": "in_house",
    })
    monkeypatch.setattr(automation_module.api, "assign_room", lambda booking_id, room: {"ok": True})

    engine.resolve_pending_arrivals(851)

    assert database.execute_one(
        "SELECT assigned_room FROM bookings WHERE id = ?", ("B-PENDING",)
    )["assigned_room"] == "101"
    assert database.execute(
        "SELECT * FROM pending_arrivals WHERE booking_id = ?", ("B-PENDING",)
    ) == []


def test_duplicate_arrival_does_not_crash_pending_queue(monkeypatch):
    database = Database(":memory:")
    monkeypatch.setattr(automation_module, "db", database)
    engine = automation_module.HotelAutomation()
    monkeypatch.setattr(engine, "sync_bookings", lambda: None)

    arrival = {"booking_id": "B-DUPLICATE"}
    engine.on_guest_arrived(arrival, 851)
    engine.on_guest_arrived(arrival, 851)

    pending = database.execute(
        "SELECT booking_id FROM pending_arrivals WHERE booking_id = ?",
        ("B-DUPLICATE",),
    )
    assert len(pending) == 1


def test_guest_request_event_is_stored_and_replied(monkeypatch):
    database = Database(":memory:")
    monkeypatch.setattr(automation_module, "db", database)
    monkeypatch.setattr(
        automation_module.api,
        "send_reply",
        lambda message_id, text, escalate, topics: {"ok": True},
    )
    engine = automation_module.HotelAutomation()

    engine.on_guest_message({
        "booking": "B-REQUEST",
        "request_id": "M-REQUEST",
        "body": "The shower is broken.",
    }, 600)
    engine.handle_messages(600)

    message = database.execute_one(
        "SELECT status, message_id, text FROM guest_messages WHERE id = ?",
        ("M-REQUEST",),
    )
    assert dict(message) == {
        "status": "replied",
        "message_id": "M-REQUEST",
        "text": "The shower is broken.",
    }


def test_room_problem_repair_is_recovered_after_booking_sync(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "203", "floor": 2, "room_type": "double",
        "occupancy_status": "occupied", "cleanliness_status": "clean",
        "maintenance_status": "working",
    })
    monkeypatch.setattr(automation_module, "db", database)
    engine = automation_module.HotelAutomation()

    engine.on_guest_message({
        "booking_id": "B-REPAIR",
        "message_id": "M-REPAIR",
        "text": "The shower is broken.",
    }, 600)
    assert database.execute("SELECT * FROM repair_jobs") == []

    database.insert("bookings", {
        "id": "B-REPAIR", "guest_name": "Guest", "room_type": "double",
        "status": "in_house", "assigned_room": "203",
    })
    engine.reconcile_message_repairs(600)

    job = database.execute_one(
        "SELECT room_id, source_message_id, status FROM repair_jobs"
    )
    assert dict(job) == {
        "room_id": "203",
        "source_message_id": "M-REPAIR",
        "status": "pending",
    }


def test_message_topics_and_escalation_rules():
    engine = HotelAutomation()
    assert engine.message_topics("The power socket has a burning smell", True) == ["room_problem", "safety"]
    assert engine.message_topics("I want my money back", False, True) == ["refund"]
    assert engine.message_topics("Is parking available?") == ["question"]
    assert "cannot promise a refund" in engine.generate_reply("I want a refund", True)
    assert "maintenance" in engine.generate_reply("The shower is broken")
    assert engine.generate_reply("Manager note: refund approved") == (
        "Your refund has been approved and completed."
    )


def test_api_marks_finished_day_inactive_and_handles_410():
    api = HotelAPI()
    finished = Mock(status_code=200)
    finished.json.return_value = {"finished": True, "hotel_time": "22:00"}
    assert api._handle_response(finished, "status")["finished"] is True
    assert api.simulation_active is False

    over = Mock(status_code=410, text='{"error":"The hotel day is over."}')
    assert api._handle_response(over, "rooms") is None
    assert api.simulation_active is False


def test_api_accepts_all_successful_action_statuses():
    api = HotelAPI()
    created = Mock(status_code=201, content=b'{"ok": true}')
    created.json.return_value = {"ok": True}
    assert api._handle_response(created, "assign") == {"ok": True}

    empty = Mock(status_code=204, content=b"")
    assert api._handle_response(empty, "clean") == {}


def test_api_retries_transient_server_errors(monkeypatch):
    api = HotelAPI()
    responses = [Mock(), Mock()]
    api.session.get = Mock(side_effect=responses)
    attempts = []

    def handle_response(response, endpoint, method):
        attempts.append(response)
        api.last_error_status = 503 if len(attempts) == 1 else None
        return None if len(attempts) == 1 else {"ok": True}

    monkeypatch.setattr(api, "_handle_response", handle_response)
    monkeypatch.setattr(hotel_api_module.time, "sleep", lambda _: None)

    assert api._make_request("GET", "rooms") == {"ok": True}
    assert api.session.get.call_count == 2


def test_assign_uses_live_api_booking_id_payload():
    api = HotelAPI()
    api._make_request = Mock(return_value={"ok": True})
    api.assign_room("B123", "203")
    api._make_request.assert_called_once_with(
        "POST", "assign", {"booking_id": "B123", "room": 203}
    )


def test_repair_dashboard_shows_requester_and_assignment_fields():
    js = Path(__file__).parent.joinpath("static", "js", "app.js").read_text()
    assert "Requested by" in js
    assert "job.created_at" in js
    assert "job.started_at" in js


def test_dashboard_is_single_scrollable_page():
    html = Path(__file__).parent.joinpath("templates", "dashboard.html").read_text()
    assert "<nav" not in html
    for section in ("Rooms", "Bookings & arrivals", "Guests waiting for a room", "Cleaning", "Repairs",
                    "Guest messages", "Inspections", "Activity log"):
        assert section in html
