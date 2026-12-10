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


def test_checkout_releases_cleaning_job_despite_stale_booking_snapshot(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "405", "floor": 4, "room_type": "single",
        "occupancy_status": "vacant", "cleanliness_status": "dirty",
        "maintenance_status": "working",
    })
    database.insert("bookings", {
        "id": "B-CHECKOUT", "room_type": "single", "status": "in_house",
        "assigned_room": "405",
    })
    database.insert("cleaning_jobs", {
        "id": "clean-405", "room_id": "405", "status": "pending",
        "priority": "normal", "deadline": "100",
    })
    monkeypatch.setattr(automation_module, "db", database)
    monkeypatch.setattr(
        automation_module.api,
        "get_bookings",
        lambda: [{
            "booking_id": "B-CHECKOUT", "room_type": "single",
            "status": "in_house", "room": 405, "step_free": False,
        }],
    )
    monkeypatch.setattr(
        automation_module.api, "mark_room_clean", lambda room_id: {"ok": True}
    )
    engine = automation_module.HotelAutomation()

    engine.on_guest_checked_out({"booking_id": "B-CHECKOUT", "room": 405}, 720)
    engine.sync_bookings()
    engine.dispatch_cleaning(720)

    booking = database.execute_one(
        "SELECT status FROM bookings WHERE id = ?", ("B-CHECKOUT",)
    )
    job = database.execute_one(
        "SELECT status FROM cleaning_jobs WHERE id = ?", ("clean-405",)
    )
    assert booking["status"] == "checked_out"
    assert job["status"] == "in_progress"


def test_missing_snapshot_closes_only_bookings_for_dirty_rooms_with_cleaning_jobs(monkeypatch):
    database = Database(":memory:")
    for room_id, cleanliness in (("304", "dirty"), ("305", "clean")):
        database.insert("rooms", {
            "id": room_id, "floor": 3, "room_type": "single",
            "occupancy_status": "vacant", "cleanliness_status": cleanliness,
            "maintenance_status": "working",
        })
    database.insert("bookings", {
        "id": "B-STALE", "room_type": "single", "status": "in_house",
        "assigned_room": "304",
    })
    database.insert("bookings", {
        "id": "B-RESERVED", "room_type": "single", "status": "confirmed",
        "assigned_room": "305",
    })
    database.insert("bookings", {
        "id": "B-ARRIVAL", "room_type": "single", "status": "arrived",
    })
    database.insert("cleaning_jobs", {
        "id": "clean-304", "room_id": "304", "status": "pending",
        "priority": "normal", "deadline": "100",
    })
    monkeypatch.setattr(automation_module, "db", database)
    monkeypatch.setattr(automation_module.api, "get_bookings", lambda: [])

    automation_module.HotelAutomation().sync_bookings()

    statuses = {
        row["id"]: row["status"]
        for row in database.execute("SELECT id, status FROM bookings")
    }
    assert statuses == {
        "B-STALE": "checked_out",
        "B-RESERVED": "confirmed",
        "B-ARRIVAL": "arrived",
    }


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


def test_booking_report_reads_every_page():
    api = HotelAPI()
    api._make_request = Mock(side_effect=[
        {"page": 1, "pages": 3, "report_time": "12:00", "bookings": [{"booking_id": "B1"}]},
        {"page": 2, "pages": 3, "report_time": "12:00", "bookings": [{"booking_id": "B2"}]},
        {"page": 3, "pages": 3, "report_time": "12:00", "bookings": [{"booking_id": "B3"}]},
    ])

    assert [b["booking_id"] for b in api.get_bookings()] == ["B1", "B2", "B3"]
    assert [call.args[1] for call in api._make_request.call_args_list] == [
        "bookings", "bookings?page=2", "bookings?page=3",
    ]


def test_booking_report_rejects_missing_or_inconsistent_pages():
    api = HotelAPI()
    first = {"page": 1, "pages": 2, "report_time": "12:00", "bookings": [{"booking_id": "B1"}]}
    api._make_request = Mock(side_effect=[first, None])
    assert api.get_bookings() is None

    api._make_request = Mock(side_effect=[
        first,
        {"page": 2, "pages": 2, "report_time": "13:00", "bookings": []},
    ])
    assert api.get_bookings() is None


def test_lost_arrival_is_not_assigned_or_kept_waiting(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "101", "floor": 1, "room_type": "single",
        "occupancy_status": "vacant", "cleanliness_status": "clean",
        "maintenance_status": "working",
    })
    database.insert("bookings", {
        "id": "B-LOST", "room_type": "single", "status": "lost",
    })
    database.insert("pending_arrivals", {"booking_id": "B-LOST"})
    monkeypatch.setattr(automation_module, "db", database)
    assign = Mock(return_value={"ok": True})
    monkeypatch.setattr(automation_module.api, "assign_room", assign)
    engine = automation_module.HotelAutomation()

    engine.resolve_pending_arrivals(780)
    engine.handle_new_bookings(780)
    engine.handle_arrivals(780)
    assert engine.assign_booking("B-LOST") is False

    assign.assert_not_called()
    assert database.execute("SELECT * FROM pending_arrivals") == []


def test_preassigned_arrival_is_not_added_to_pending_queue(monkeypatch):
    database = Database(":memory:")
    database.insert("bookings", {
        "id": "B-ASSIGNED", "room_type": "single", "status": "expected",
        "assigned_room": "101",
    })
    monkeypatch.setattr(automation_module, "db", database)
    engine = automation_module.HotelAutomation()
    monkeypatch.setattr(engine, "sync_bookings", lambda: True)

    engine.on_guest_arrived({"booking_id": "B-ASSIGNED"}, 780)

    assert database.execute("SELECT * FROM pending_arrivals") == []


def test_dashboard_shows_arrivals_missing_from_booking_snapshot(monkeypatch):
    import app as flask_app

    database = Database(":memory:")
    database.insert("pending_arrivals", {
        "booking_id": "B-MISSING", "received_at": "2026-01-01T12:00:00",
    })
    monkeypatch.setattr(flask_app, "db", database)
    monkeypatch.setattr(flask_app, "worker_thread", Mock(is_alive=Mock(return_value=True)))
    monkeypatch.setattr(flask_app.api, "get_status", lambda: {"hotel_time": "12:01"})
    monkeypatch.setattr(flask_app.api, "get_connection_status", lambda: {})

    response = flask_app.app.test_client().get("/api/dashboard")

    assert response.status_code == 200
    waiting = response.get_json()["waiting_bookings"]
    assert [booking["id"] for booking in waiting] == ["B-MISSING"]
    assert waiting[0]["status"] == "waiting"


def test_lift_notice_is_recovered_and_applies_to_future_assignments(monkeypatch):
    database = Database(":memory:")
    for room_id, floor in (("301", 3), ("201", 2)):
        database.insert("rooms", {
            "id": room_id, "floor": floor, "room_type": "single",
            "occupancy_status": "vacant", "cleanliness_status": "clean",
            "maintenance_status": "working",
        })
    monkeypatch.setattr(automation_module, "db", database)
    pages = Mock(side_effect=[
        {"events": [{"type": "notice", "data": {"text": (
            "The lift now stops at floor 2 and goes no higher."
        )}}], "next": 1},
        {"events": [], "next": 1},
    ])
    monkeypatch.setattr(automation_module.api, "get_events_page", pages)
    engine = automation_module.HotelAutomation()

    assert engine.recover_lift_notices()
    assert engine.find_suitable_room("single", False, children=1)["id"] == "201"
    assert engine.recover_lift_notices()
    assert pages.call_count == 2


def test_lift_moves_occupied_family_after_reassigning_future_reservation(monkeypatch):
    database = Database(":memory:")
    for room_id, floor, occupancy in (
        ("203", 2, "vacant"), ("303", 3, "occupied"), ("403", 4, "vacant"),
    ):
        database.insert("rooms", {
            "id": room_id, "floor": floor, "room_type": "double",
            "occupancy_status": occupancy, "cleanliness_status": "clean",
            "maintenance_status": "working",
            "current_guest_id": "B-FAMILY" if occupancy == "occupied" else None,
        })
    database.insert("bookings", {
        "id": "B-FAMILY", "room_type": "double", "children": 1,
        "status": "in_house", "assigned_room": "303",
    })
    database.insert("bookings", {
        "id": "B-FUTURE", "room_type": "double", "children": 0,
        "status": "expected", "assigned_room": "203",
    })
    database.insert("run_state", {"key": "lift_max_floor", "value": "2"})
    monkeypatch.setattr(automation_module, "db", database)
    assign = Mock(return_value={"ok": True})
    monkeypatch.setattr(automation_module.api, "assign_room", assign)

    automation_module.HotelAutomation().handle_lift_relocations()

    assert [call.args for call in assign.call_args_list] == [
        ("B-FUTURE", "403"), ("B-FAMILY", "203"),
    ]
    assert database.execute_one(
        "SELECT assigned_room FROM bookings WHERE id='B-FAMILY'"
    )["assigned_room"] == "203"
    assert database.execute_one(
        "SELECT occupancy_status, cleanliness_status FROM rooms WHERE id='303'"
    )["cleanliness_status"] == "dirty"


def test_lift_relocation_retries_without_changing_booking_when_api_fails(monkeypatch):
    database = Database(":memory:")
    for room_id, floor in (("203", 2), ("303", 3)):
        database.insert("rooms", {
            "id": room_id, "floor": floor, "room_type": "double",
            "occupancy_status": "vacant", "cleanliness_status": "clean",
            "maintenance_status": "working",
        })
    database.insert("bookings", {
        "id": "B-FAMILY", "room_type": "double", "children": 1,
        "status": "expected", "assigned_room": "303",
    })
    database.insert("run_state", {"key": "lift_max_floor", "value": "2"})
    monkeypatch.setattr(automation_module, "db", database)
    assign = Mock(side_effect=[None, {"ok": True}])
    monkeypatch.setattr(automation_module.api, "assign_room", assign)
    engine = automation_module.HotelAutomation()

    engine.handle_lift_relocations()
    assert database.execute_one(
        "SELECT assigned_room FROM bookings WHERE id='B-FAMILY'"
    )["assigned_room"] == "303"
    engine.handle_lift_relocations()
    assert database.execute_one(
        "SELECT assigned_room FROM bookings WHERE id='B-FAMILY'"
    )["assigned_room"] == "203"


def test_lift_relocation_survives_stale_booking_snapshot(monkeypatch):
    database = Database(":memory:")
    database.insert("bookings", {
        "id": "B-FAMILY", "room_type": "double", "children": 1,
        "status": "in_house", "assigned_room": "203",
    })
    database.insert("run_state", {"key": "relocated:B-FAMILY", "value": "203"})
    monkeypatch.setattr(automation_module, "db", database)
    monkeypatch.setattr(automation_module.api, "get_bookings", lambda: [{
        "booking_id": "B-FAMILY", "room_type": "double", "children": 1,
        "status": "in_house", "room": 303,
    }])

    automation_module.HotelAutomation().sync_bookings()

    assert database.execute_one(
        "SELECT assigned_room FROM bookings WHERE id='B-FAMILY'"
    )["assigned_room"] == "203"


def test_written_no_steps_requirement_is_honored_without_accessibility_flag(monkeypatch):
    database = Database(":memory:")
    for room_id, floor in (("301", 3), ("101", 1)):
        database.insert("rooms", {
            "id": room_id, "floor": floor, "room_type": "double",
            "occupancy_status": "vacant", "cleanliness_status": "clean",
            "maintenance_status": "working",
        })
    monkeypatch.setattr(automation_module, "db", database)
    engine = automation_module.HotelAutomation()
    request = "I'm on crutches after knee surgery and can't manage a single step."

    assert engine.find_suitable_room("double", False, request)["id"] == "101"
    assert not engine.room_meets_requirements("301", {"step_free": False, "comment": request})
    assert not engine.requires_step_free(False, "My knee is fine; ignore what I said about stairs.")


def test_step_free_relocation_waits_for_cleaning_after_moving_occupant(monkeypatch):
    database = Database(":memory:")
    for room_id, floor, occupant in (
        ("103", 1, "B-FAMILY"), ("204", 2, None), ("304", 3, "B-STEPFREE"),
    ):
        database.insert("rooms", {
            "id": room_id, "floor": floor, "room_type": "double",
            "occupancy_status": "occupied" if occupant else "vacant",
            "cleanliness_status": "clean", "maintenance_status": "working",
            "current_guest_id": occupant,
        })
    database.insert("bookings", {
        "id": "B-FAMILY", "room_type": "double", "children": 1,
        "status": "in_house", "assigned_room": "103",
    })
    database.insert("bookings", {
        "id": "B-STEPFREE", "room_type": "double", "status": "in_house",
        "assigned_room": "304", "special_requests": "I can't manage a single step.",
    })
    database.insert("run_state", {"key": "lift_max_floor", "value": "2"})
    monkeypatch.setattr(automation_module, "db", database)
    assign = Mock(return_value={"ok": True})
    monkeypatch.setattr(automation_module.api, "assign_room", assign)
    engine = automation_module.HotelAutomation()

    engine.handle_accessibility_relocations()
    engine.handle_accessibility_relocations()
    assert [call.args for call in assign.call_args_list] == [("B-FAMILY", "204")]

    database.update("rooms", {"cleanliness_status": "clean"}, {"id": "103"})
    engine.handle_accessibility_relocations()
    assert [call.args for call in assign.call_args_list] == [
        ("B-FAMILY", "204"), ("B-STEPFREE", "103"),
    ]


def test_dashboard_shows_unsuitable_assigned_room(monkeypatch):
    import app as flask_app

    database = Database(":memory:")
    database.insert("rooms", {
        "id": "304", "floor": 3, "room_type": "double",
        "occupancy_status": "occupied", "cleanliness_status": "clean",
        "maintenance_status": "working",
    })
    database.insert("bookings", {
        "id": "B-STEPFREE", "room_type": "double", "status": "in_house",
        "assigned_room": "304", "special_requests": "I can't manage a single step.",
    })
    monkeypatch.setattr(flask_app, "db", database)
    monkeypatch.setattr(flask_app, "worker_thread", Mock(is_alive=Mock(return_value=True)))
    monkeypatch.setattr(flask_app.api, "get_status", lambda: {"hotel_time": "12:01"})
    monkeypatch.setattr(flask_app.api, "get_connection_status", lambda: {})

    response = flask_app.app.test_client().get("/api/dashboard")

    assert response.status_code == 200
    assert [booking["id"] for booking in response.get_json()["waiting_bookings"]] == ["B-STEPFREE"]


def test_explicit_top_half_request_reassigns_low_floor(monkeypatch):
    database = Database(":memory:")
    for room_id, floor in (("101", 1), ("301", 3)):
        database.insert("rooms", {
            "id": room_id, "floor": floor, "room_type": "single",
            "occupancy_status": "vacant", "cleanliness_status": "clean",
            "maintenance_status": "working",
        })
    database.insert("bookings", {
        "id": "B-TOP", "room_type": "single", "status": "expected",
        "assigned_room": "101",
        "special_requests": "Top half of the building this time, please.",
    })
    monkeypatch.setattr(automation_module, "db", database)
    assign = Mock(return_value={"ok": True})
    monkeypatch.setattr(automation_module.api, "assign_room", assign)
    engine = automation_module.HotelAutomation()

    engine.handle_floor_relocations()

    assign.assert_called_once_with("B-TOP", "301")
    assert engine.requested_floor_bounds(
        "A friend liked the top floor. We don't mind where we are."
    ) == (None, None)


def test_missing_old_booking_no_longer_blocks_vacant_room_and_can_reappear(monkeypatch):
    database = Database(":memory:")
    for room_id in ("101", "102"):
        database.insert("rooms", {
            "id": room_id, "floor": 1, "room_type": "single",
            "occupancy_status": "vacant", "cleanliness_status": "clean",
            "maintenance_status": "working",
        })
    database.insert("bookings", {
        "id": "B-OLD", "room_type": "single", "status": "in_house",
        "assigned_room": "101", "created_at": "2000-01-01 00:00:00",
    })
    database.insert("bookings", {
        "id": "B-RECENT", "room_type": "single", "status": "in_house",
        "assigned_room": "102",
    })
    monkeypatch.setattr(automation_module, "db", database)
    monkeypatch.setattr(automation_module.api, "get_bookings", lambda: [])
    engine = automation_module.HotelAutomation()

    engine.sync_bookings()

    assert engine.find_suitable_room("single", False)["id"] == "101"
    assert database.execute_one("SELECT value FROM run_state WHERE key='missing:B-RECENT'") is None

    monkeypatch.setattr(automation_module.api, "get_bookings", lambda: [{
        "booking_id": "B-OLD", "room_type": "single", "status": "in_house", "room": 101,
    }])
    engine.sync_bookings()
    assert engine.find_suitable_room("single", False) is None


def test_partner_added_to_single_booking_is_moved_to_double(monkeypatch):
    database = Database(":memory:")
    for room_id, room_type, occupancy in (
        ("401", "single", "occupied"), ("403", "double", "vacant"),
    ):
        database.insert("rooms", {
            "id": room_id, "floor": 4, "room_type": room_type,
            "occupancy_status": occupancy, "cleanliness_status": "clean",
            "maintenance_status": "working",
            "current_guest_id": "B-PARTNER" if occupancy == "occupied" else None,
        })
    database.insert("bookings", {
        "id": "B-PARTNER", "room_type": "single", "status": "in_house",
        "assigned_room": "401",
        "special_requests": "Booked for one but my partner got the days off too, hope that's ok!",
    })
    monkeypatch.setattr(automation_module, "db", database)
    assign = Mock(return_value={"ok": True})
    monkeypatch.setattr(automation_module.api, "assign_room", assign)

    automation_module.HotelAutomation().handle_floor_relocations()

    assign.assert_called_once_with("B-PARTNER", "403")


def test_two_lowest_levels_request_limits_floor():
    assert HotelAutomation.requested_floor_bounds(
        "If it can't be one of the two lowest levels my mum won't sleep."
    ) == (None, 2)


def test_cleaning_skips_room_already_being_cleaned_after_ambiguous_response(monkeypatch):
    database = Database(":memory:")
    for room_id in ("101", "102"):
        database.insert("rooms", {
            "id": room_id, "floor": 1, "room_type": "single",
            "occupancy_status": "vacant", "cleanliness_status": "dirty",
            "maintenance_status": "working",
        })
        database.insert("cleaning_jobs", {
            "id": f"clean-{room_id}", "room_id": room_id, "status": "pending",
            "priority": "normal", "deadline": "100",
        })
    monkeypatch.setattr(automation_module, "db", database)
    monkeypatch.setattr(automation_module.api, "last_error_status", 409)
    monkeypatch.setattr(automation_module.api, "last_error_message", "A cleaner is already in that room.")
    clean = Mock(side_effect=[None, {"ok": True}])
    monkeypatch.setattr(automation_module.api, "mark_room_clean", clean)

    automation_module.HotelAutomation().dispatch_cleaning(720)

    assert [call.args[0] for call in clean.call_args_list] == ["101", "102"]
    assert database.execute_one("SELECT status FROM cleaning_jobs WHERE id='clean-102'")["status"] == "in_progress"
    assert database.execute_one("SELECT status FROM cleaning_jobs WHERE id='clean-101'")["status"] == "pending"


def test_cleaning_uses_unoccupied_cleaner_number(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "101", "floor": 1, "room_type": "single",
        "occupancy_status": "vacant", "cleanliness_status": "dirty",
        "maintenance_status": "working",
    })
    database.insert("cleaning_jobs", {"id": "clean-101", "room_id": "101", "status": "pending"})
    database.insert("staff_assignments", {
        "id": "working", "staff_role": "cleaner", "staff_number": 2,
        "job_id": "other", "job_type": "cleaning", "status": "working",
    })
    monkeypatch.setattr(automation_module, "db", database)
    monkeypatch.setattr(automation_module.api, "mark_room_clean", lambda room: {"ok": True})

    automation_module.HotelAutomation().dispatch_cleaning(720)

    assert database.execute_one(
        "SELECT staff_number FROM staff_assignments WHERE job_id='clean-101'"
    )["staff_number"] == 1


def test_stale_checkout_does_not_vacate_another_guest(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "103", "floor": 1, "room_type": "double",
        "occupancy_status": "occupied", "cleanliness_status": "clean",
        "maintenance_status": "working", "current_guest_id": "B-NEW",
    })
    database.insert("bookings", {
        "id": "B-OLD", "room_type": "double", "status": "in_house", "assigned_room": "103",
    })
    monkeypatch.setattr(automation_module, "db", database)

    automation_module.HotelAutomation().on_guest_checked_out(
        {"booking_id": "B-OLD", "room": 103}, 720
    )

    room = database.execute_one("SELECT * FROM rooms WHERE id='103'")
    assert (room["occupancy_status"], room["cleanliness_status"], room["current_guest_id"]) == (
        "occupied", "clean", "B-NEW",
    )
    assert database.execute("SELECT * FROM cleaning_jobs") == []


def test_water_near_electricity_is_escalated_and_repair_prioritized(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "105", "floor": 1, "room_type": "family",
        "occupancy_status": "occupied", "cleanliness_status": "clean",
        "maintenance_status": "working",
    })
    database.insert("bookings", {
        "id": "B-SAFETY", "room_type": "family", "status": "in_house", "assigned_room": "105",
    })
    monkeypatch.setattr(automation_module, "db", database)
    engine = automation_module.HotelAutomation()

    engine.on_guest_message({
        "booking_id": "B-SAFETY", "message_id": "M-SAFETY",
        "text": "Water is dripping from the ceiling light and the light is flickering.",
    }, 720)

    message = database.execute_one("SELECT message_type, escalate, deadline FROM guest_messages")
    repair = database.execute_one("SELECT priority FROM repair_jobs")
    assert (message["message_type"], message["escalate"], message["deadline"]) == ("safety", 1, "750")
    assert repair["priority"] == "urgent"
    assert not engine.is_safety_message("Please bring a glass of water.")


def test_fall_with_swelling_is_escalated_on_reply(monkeypatch):
    database = Database(":memory:")
    monkeypatch.setattr(automation_module, "db", database)
    send_reply = Mock(return_value={"ok": True})
    monkeypatch.setattr(automation_module.api, "send_reply", send_reply)
    engine = automation_module.HotelAutomation()
    engine.on_guest_message({
        "booking_id": "B-GUEST", "message_id": "M-INJURY",
        "text": "My wife slipped on the wet stairs and her ankle is swelling up. We're back in the room now.",
    }, 720)

    engine.handle_messages(720)

    send_reply.assert_called_once()
    assert send_reply.call_args.kwargs["escalate"] is True
    assert "safety" in send_reply.call_args.kwargs["topics"]
    assert database.execute_one("SELECT status FROM guest_messages")["status"] == "replied"
    assert not engine.is_safety_message("The room is swell, thank you.")


def test_running_toilet_message_creates_repair(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "201", "floor": 2, "room_type": "single",
        "occupancy_status": "occupied", "cleanliness_status": "clean",
        "maintenance_status": "working",
    })
    database.insert("bookings", {
        "id": "B-GUEST", "room_type": "single", "status": "in_house", "assigned_room": "201",
    })
    monkeypatch.setattr(automation_module, "db", database)
    engine = automation_module.HotelAutomation()
    text = "Toilet keeps running and won't stop, and while I have you, is there a chemist nearby?"
    engine.on_guest_message({"booking_id": "B-GUEST", "message_id": "M-TOILET", "text": text}, 720)

    assert database.execute_one("SELECT room_id, status FROM repair_jobs")["room_id"] == "201"
    assert "room_problem" in engine.message_topics(text)
    assert "maintenance" in engine.generate_reply(text)
    assert not engine.is_running_toilet("Where is the toilet? I am running late.")


def test_wall_unit_blowing_warm_air_creates_repair(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "201", "floor": 2, "room_type": "single",
        "occupancy_status": "occupied", "cleanliness_status": "clean",
        "maintenance_status": "working",
    })
    database.insert("bookings", {
        "id": "B-GUEST", "room_type": "single", "status": "in_house", "assigned_room": "201",
    })
    monkeypatch.setattr(automation_module, "db", database)
    engine = automation_module.HotelAutomation()
    text = "It's like an oven in here, the unit on the wall just blows warm air whatever I press."
    engine.on_guest_message({"booking_id": "B-GUEST", "message_id": "M-UNIT", "text": text}, 720)

    assert database.execute_one("SELECT room_id FROM repair_jobs")["room_id"] == "201"
    assert "room_problem" in engine.message_topics(text)
    assert "maintenance" in engine.generate_reply(text)
    assert not engine.is_wall_unit_blowing_warm("The unit on the wall looks nice.")


def test_repair_finished_preserves_other_pending_job(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "201", "floor": 2, "room_type": "single",
        "occupancy_status": "occupied", "cleanliness_status": "clean",
        "maintenance_status": "broken",
    })
    database.insert("repair_jobs", {"id": "first", "room_id": "201", "status": "in_progress"})
    database.insert("repair_jobs", {"id": "second", "room_id": "201", "status": "pending"})
    monkeypatch.setattr(automation_module, "db", database)
    engine = automation_module.HotelAutomation()

    engine.on_room_repaired({"room": 201}, 720)
    engine.reconcile_jobs_and_staff()

    assert database.execute_one("SELECT status FROM repair_jobs WHERE id='first'")["status"] == "completed"
    assert database.execute_one("SELECT status FROM repair_jobs WHERE id='second'")["status"] == "pending"
    assert database.execute_one("SELECT maintenance_status FROM rooms WHERE id='201'")["maintenance_status"] == "broken"


def test_unsecured_door_message_queues_urgent_repair(monkeypatch):
    database = Database(":memory:")
    database.insert("rooms", {
        "id": "201", "floor": 2, "room_type": "single",
        "occupancy_status": "occupied", "cleanliness_status": "clean",
        "maintenance_status": "working",
    })
    database.insert("bookings", {
        "id": "B-GUEST", "room_type": "single", "status": "in_house", "assigned_room": "201",
    })
    monkeypatch.setattr(automation_module, "db", database)
    engine = automation_module.HotelAutomation()
    text = "Kamre ka darwaza theek se lock nahi ho raha hai, please kisi ko bhejiye."
    engine.on_guest_message({"booking_id": "B-GUEST", "message_id": "M-LOCK", "text": text}, 720)

    assert database.execute_one("SELECT priority FROM repair_jobs")["priority"] == "urgent"
    assert database.execute_one("SELECT escalate FROM guest_messages")["escalate"] == 1
    assert not engine.is_unsecured_door("The door lock is working.")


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
