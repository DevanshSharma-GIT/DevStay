"""Hotel automation engine - main business logic."""
import logging
import re
from datetime import datetime, timedelta
from typing import Dict, List, Optional
from database import db
from hotel_api import api
import json
import uuid

# Try to import activity log (lazy load to avoid circular imports)
try:
    from activity_log import activity_log
except ImportError:
    activity_log = None

logger = logging.getLogger(__name__)

HOTEL_HOURS = (6, 22)  # 06:00 to 22:00
ARRIVAL_WAIT_TIMEOUT = 30  # hotel minutes
CLEANING_DEADLINE = 4 * 60  # hotel minutes
REPAIR_DEADLINE = 2 * 60  # hotel minutes
REPLY_DEADLINE = 2 * 60  # hotel minutes
SAFETY_REPLY_DEADLINE = 30  # hotel minutes
CLEANING_JOB_DURATION = 30  # hotel minutes
REPAIR_JOB_DURATION = 45  # hotel minutes
MAX_CLEANERS = 2
MAX_REPAIR_STAFF = 1


def convert_hotel_time_to_minutes(hotel_time_str: str) -> int:
    """Convert hotel time from 'HH:MM' format to minutes since midnight."""
    if isinstance(hotel_time_str, int):
        return hotel_time_str  # Already in minutes
    if not hotel_time_str or ':' not in str(hotel_time_str):
        return 0
    try:
        parts = str(hotel_time_str).split(':')
        hours = int(parts[0])
        minutes = int(parts[1])
        return hours * 60 + minutes
    except (ValueError, IndexError):
        logger.warning(f"Cannot parse hotel_time: {hotel_time_str}")
        return 0


class HotelAutomation:
    """Main automation engine."""

    def __init__(self):
        self.last_event_id = 0
        self.lift_notices_recovered = False
        self.load_cursor()

    def load_cursor(self):
        """Load last processed event ID."""
        result = db.execute_one("SELECT last_event_id FROM api_events_cursor LIMIT 1")
        if result:
            self.last_event_id = result[0]

    def save_cursor(self):
        """Save last processed event ID."""
        with db.get_connection() as conn:
            conn.execute("INSERT OR REPLACE INTO api_events_cursor (id, last_event_id) VALUES (1, ?)", (self.last_event_id,))

    def run_cycle(self):
        """Execute one automation cycle."""
        try:
            # Sync state
            status = api.get_status()
            if not status:
                return False

            hotel_time_str = status.get("hotel_time", "0:00")
            hotel_time = convert_hotel_time_to_minutes(hotel_time_str)
            logger.info(f"Running cycle at hotel_time: {hotel_time_str} ({hotel_time} minutes)")
            self.prepare_simulation_run(hotel_time, bool(status.get("finished", False)))

            # Sync rooms and bookings
            if not self.sync_rooms() or not self.sync_bookings():
                return False

            if not self.recover_lift_notices():
                return False
            # Process events after snapshots so arrivals and notices resolve bookings.
            self.process_events(hotel_time)
            self.resolve_pending_arrivals(hotel_time)
            self.reconcile_jobs_and_staff()

            # Automation logic
            self.handle_accessibility_relocations()
            self.handle_lift_relocations()
            self.handle_floor_relocations()
            self.handle_new_bookings(hotel_time)
            self.handle_arrivals(hotel_time)
            self.handle_checkouts(hotel_time)
            self.handle_messages(hotel_time)
            self.reconcile_message_repairs(hotel_time)
            self.dispatch_cleaning(hotel_time)
            self.dispatch_repairs(hotel_time)
            self.handle_inspection_holds(hotel_time)
            self.check_deadlines(hotel_time)

            return True
        except Exception as e:
            logger.error(f"Error in automation cycle: {e}", exc_info=True)
            return False

    def prepare_simulation_run(self, hotel_time: int, finished: bool) -> None:
        """Clear operational state when the API starts a fresh hotel day."""
        previous_time = db.execute_one(
            "SELECT value FROM run_state WHERE key = 'last_hotel_time'"
        )
        previous_finished = db.execute_one(
            "SELECT value FROM run_state WHERE key = 'finished'"
        )
        previous_minutes = int(previous_time[0]) if previous_time and previous_time[0] else None
        was_finished = bool(previous_finished and previous_finished[0] == "1")
        new_day = (
            previous_minutes is not None
            and hotel_time < previous_minutes - 60
        )
        run_ended = finished and not was_finished
        if new_day or run_ended:
            self.clear_run_data()
            self.last_event_id = 0
            self.lift_notices_recovered = False
            db.execute("DELETE FROM run_state WHERE key = 'lift_max_floor' OR key LIKE 'relocated:%' OR key LIKE 'missing:%'")
            logger.info(
                "Cleared hotel-day state (%s)",
                "new day" if new_day else "day finished",
            )

        db.update(
            "run_state",
            {"value": str(hotel_time)},
            {"key": "last_hotel_time"},
        ) if previous_time else db.insert("run_state", {
            "key": "last_hotel_time", "value": str(hotel_time)
        })
        if previous_finished:
            db.update("run_state", {"value": "1" if finished else "0"}, {"key": "finished"})
        else:
            db.insert("run_state", {"key": "finished", "value": "1" if finished else "0"})

    @staticmethod
    def clear_run_data() -> None:
        """Remove operational records so the dashboard never mixes hotel days."""
        for table in (
            "bookings", "rooms", "cleaning_jobs", "repair_jobs",
            "guest_messages", "inspection_holds", "staff_assignments",
            "action_history", "activity_log", "pending_arrivals",
        ):
            db.execute(f"DELETE FROM {table}")
        db.update("api_events_cursor", {"last_event_id": 0}, {"id": 1})
        if activity_log:
            activity_log.clear()

    def process_events(self, hotel_time):
        """Process new events from API."""
        while True:
            page = api.get_events_page(after=self.last_event_id)
            if not page:
                return
            events = page.get("events", [])
            if not events:
                break

            for event in events:
                event_id = event.get("event_id", event.get("id"))
                event_type = event.get("type")
                data = event.get("data", {})
                if event_id is not None:
                    self.last_event_id = str(event_id)
                logger.info(f"Processing event {event_id}: {event_type}")

                if event_type == "booking.created":
                    self.on_booking_created(data, hotel_time)
                elif event_type in ("guest.arrived", "booking.guest_arrived"):
                    self.on_guest_arrived(data, hotel_time)
                elif event_type in ("guest.checked_out", "booking.guest_checked_out"):
                    self.on_guest_checked_out(data, hotel_time)
                elif event_type in ("cleaning.finished", "room.cleaned"):
                    self.on_room_cleaned(data, hotel_time)
                elif event_type in ("repair.finished", "room.repaired"):
                    self.on_room_repaired(data, hotel_time)
                elif event_type in (
                    "message.received",
                    "guest.message",
                    "guest.request",
                    "guest.request.received",
                    "message.requested",
                ) or (
                    event_type
                    and ("message" in event_type or event_type.startswith("guest.request"))
                ):
                    self.on_guest_message(data, hotel_time)
                elif event_type == "notice":
                    self.on_notice(data, hotel_time)
                elif event_type == "inspection.completed":
                    self.on_inspection_completed(data, hotel_time)
                elif event_type in ("booking.changed", "booking.cancelled"):
                    logger.info(f"Booking update {event_type}: {data.get('booking_id')}")

            next_after = page.get("next") or page.get("next_after") or page.get("cursor")
            if next_after is None or str(next_after) == str(self.last_event_id):
                break
            # The API's pagination cursor is numeric even when event_id is opaque
            # (for example, E13). Persist the pagination cursor, not the event ID.
            self.last_event_id = str(next_after)
        self.save_cursor()

    def sync_rooms(self):
        """Sync room states from API."""
        rooms = api.get_rooms()
        if rooms is None:
            return False
        if not rooms:
            return True

        for room in rooms:
            room_id = room.get("room")  # API uses "room" not "id"
            existing = db.execute_one(
                "SELECT id, maintenance_status FROM rooms WHERE id = ?",
                (room_id,),
            )
            
            # Map API fields to database fields
            maintenance_status = (
                existing["maintenance_status"]
                if existing and existing["maintenance_status"] == "broken"
                else room.get("maintenance_status", "working")
            )
            room_data = {
                "id": room_id,
                "floor": room.get("floor"),
                "room_type": room.get("type"),  # API uses "type"
                "occupancy_status": "occupied" if room.get("occupied_by") else "vacant",
                "cleanliness_status": "clean" if room.get("clean") else "dirty",
                "maintenance_status": maintenance_status,
                "last_updated": datetime.utcnow().isoformat(),
                "current_guest_id": room.get("occupied_by")
            }

            if existing:
                db.update("rooms", room_data, {"id": room_id})
            else:
                db.insert("rooms", room_data)
        return True

    def sync_bookings(self):
        """Sync bookings from API."""
        bookings = api.get_bookings()
        if bookings is None:
            return False

        live_booking_ids = set()
        for booking in bookings:
            booking_id = booking.get("booking_id")
            live_booking_ids.add(booking_id)
            db.execute("DELETE FROM run_state WHERE key = ?", (f"missing:{booking_id}",))
            current = db.execute_one(
                "SELECT id, status, assigned_room FROM bookings WHERE id = ?",
                (booking_id,),
            )
            existing = current
            incoming_room = booking.get("room")
            relocation = db.execute_one(
                "SELECT value FROM run_state WHERE key = ?", (f"relocated:{booking_id}",)
            )
            if relocation:
                if booking.get("status") in ("checked_out", "completed", "cancelled", "lost"):
                    db.execute("DELETE FROM run_state WHERE key = ?", (f"relocated:{booking_id}",))
                elif str(incoming_room) == relocation["value"]:
                    db.execute("DELETE FROM run_state WHERE key = ?", (f"relocated:{booking_id}",))
                else:
                    incoming_room = relocation["value"]
            # The booking report is refreshed only once per hotel hour. Do not
            # erase a room assigned successfully by this worker when that
            # stale report still contains room=null.
            if (
                incoming_room is None
                and current
                and current["assigned_room"] is not None
                and booking.get("status") not in ("checked_out", "completed", "cancelled", "lost")
            ):
                incoming_room = current["assigned_room"]
            status = booking.get("status")
            if (
                current
                and current["status"] in ("checked_out", "completed", "cancelled", "lost")
                and status not in ("checked_out", "completed", "cancelled", "lost")
            ):
                status = current["status"]
            if incoming_room and not self.room_meets_requirements(
                incoming_room, booking
            ):
                logger.warning(
                    "Unsuitable API room %s for booking %s; relocation required",
                    incoming_room,
                    booking_id,
                )
            
            booking_data = {
                "id": booking_id,
                "guest_name": booking.get("guest"),  # API uses "guest" not "guest_name"
                "room_type": booking.get("room_type"),
                "accessibility_required": booking.get("step_free", False),  # API uses "step_free"
                "status": status,
                "assigned_room": incoming_room,  # API uses "room"
                "special_requests": booking.get("comment", ""),
                "children": booking.get("children", 0),
                "nights": booking.get("nights", 1),
                "arrival_time": booking.get("arrival_time"),
                "checkout_due": booking.get("checkout_due"),
                "check_in_time": booking.get("arrival_time"),
                "check_out_time": booking.get("checkout_due")
            }

            if existing:
                db.update("bookings", booking_data, {"id": booking_id})
            else:
                db.insert("bookings", booking_data)

        # A checkout can disappear from the API snapshot while its local
        # booking still reserves a room. A pending cleaning job plus a live
        # vacant/dirty room is enough evidence to release that stale booking.
        stale_bookings = db.execute("""
            SELECT b.id
            FROM bookings b
            JOIN rooms r ON r.id = b.assigned_room
            WHERE b.status NOT IN ('checked_out', 'completed', 'cancelled', 'lost')
              AND r.occupancy_status = 'vacant'
              AND r.cleanliness_status = 'dirty'
              AND EXISTS (
                  SELECT 1 FROM cleaning_jobs c
                  WHERE c.room_id = b.assigned_room
                    AND c.status IN ('pending', 'in_progress')
              )
        """)
        for booking in stale_bookings:
            if booking["id"] not in live_booking_ids:
                db.update(
                    "bookings",
                    {"status": "checked_out"},
                    {"id": booking["id"]},
                )
        missing_bookings = db.execute("""
            SELECT b.id FROM bookings b JOIN rooms r ON r.id = b.assigned_room
            WHERE b.status = 'in_house' AND r.occupancy_status = 'vacant'
              AND datetime(b.created_at) < datetime('now', '-10 minutes')
        """)
        for booking in missing_bookings:
            if booking["id"] not in live_booking_ids:
                key = f"missing:{booking['id']}"
                if not db.execute_one("SELECT key FROM run_state WHERE key = ?", (key,)):
                    db.insert("run_state", {"key": key, "value": "1"})
                    logger.warning("Booking %s is absent from the complete report and its room is vacant", booking["id"])
        return True

    def reconcile_jobs_and_staff(self):
        """Use the live room state to close completed work and free staff."""
        for assignment in db.execute("""
            SELECT s.job_id, s.job_type
            FROM staff_assignments s
            LEFT JOIN cleaning_jobs c ON s.job_type = 'cleaning' AND s.job_id = c.id
            LEFT JOIN repair_jobs r ON s.job_type = 'repair' AND s.job_id = r.id
            WHERE s.status = 'working'
              AND (c.status = 'completed' OR r.status = 'completed'
                   OR (c.id IS NULL AND r.id IS NULL))
        """):
            db.update("staff_assignments", {
                "status": "completed",
                "end_time": datetime.utcnow().isoformat(),
            }, {"job_id": assignment["job_id"], "status": "working"})

        for job in db.execute("""
            SELECT * FROM cleaning_jobs
            WHERE status IN ('pending', 'in_progress')
        """):
            room = db.execute_one(
                "SELECT occupancy_status, cleanliness_status FROM rooms WHERE id = ?",
                (job["room_id"],),
            )
            if room and room["cleanliness_status"] == "clean":
                db.update("cleaning_jobs", {
                    "status": "completed",
                    "completed_at": datetime.utcnow().isoformat(),
                }, {"id": job["id"]})
                db.update("staff_assignments", {
                    "status": "completed",
                    "end_time": datetime.utcnow().isoformat(),
                }, {"job_id": job["id"], "status": "working"})

    def handle_new_bookings(self, hotel_time):
        """Handle new bookings by pre-allocating rooms."""
        # Find unassigned pending bookings
        bookings = db.execute("""
            SELECT * FROM bookings 
            WHERE status NOT IN ('checked_out', 'completed', 'cancelled', 'lost')
              AND assigned_room IS NULL
            ORDER BY
                CASE
                    WHEN status IN ('in_house', 'arrived', 'waiting') THEN 0
                    ELSE 1
                END,
                COALESCE(arrival_time, created_at) ASC,
                created_at ASC,
                id ASC
        """)

        for booking in bookings:
            booking_id = booking["id"]
            room_type = booking["room_type"]
            accessibility = booking["accessibility_required"]
            special_requests = booking["special_requests"] or ""

            # Find suitable room
            room = self.find_suitable_room(room_type, accessibility, special_requests, booking["children"])
            if room:
                result = api.assign_room(booking_id, room["id"])
                if result:
                    db.update("bookings", {"assigned_room": room["id"]}, {"id": booking_id})
                    logger.info(f"Assigned room {room['id']} to booking {booking_id}")

    def handle_arrivals(self, hotel_time):
        """Handle guest arrivals."""
        bookings = db.execute("""
            SELECT * FROM bookings 
            WHERE status NOT IN ('checked_out', 'completed', 'cancelled', 'lost')
              AND assigned_room IS NULL
            ORDER BY
                CASE
                    WHEN status IN ('in_house', 'arrived', 'waiting') THEN 0
                    ELSE 1
                END,
                COALESCE(arrival_time, created_at) ASC,
                created_at ASC,
                id ASC
        """)
        refreshed_rooms = False

        for booking in bookings:
            # Retry every cycle so a booking that appeared after its arrival
            # event is assigned as soon as the API exposes its details.
            assigned = self.assign_booking(booking["id"])
            if not assigned and not refreshed_rooms:
                # A room snapshot can be stale independently of the booking
                # snapshot. Refresh once before declaring the arrival blocked.
                self.sync_rooms()
                refreshed_rooms = True
                assigned = self.assign_booking(booking["id"])
            if assigned:
                db.execute(
                    "DELETE FROM pending_arrivals WHERE booking_id = ?",
                    (booking["id"],),
                )
            if not assigned:
                logger.warning(
                    "Waiting booking %s still has no suitable assigned room",
                    booking["id"],
                )

    def resolve_pending_arrivals(self, hotel_time):
        """Retry arrivals whose event preceded the booking snapshot."""
        for pending in db.execute("SELECT * FROM pending_arrivals"):
            booking = db.execute_one(
                "SELECT id, status FROM bookings WHERE id = ?",
                (pending["booking_id"],),
            )
            if not booking:
                db.update(
                    "pending_arrivals",
                    {"last_attempt": datetime.utcnow().isoformat()},
                    {"booking_id": pending["booking_id"]},
                )
                continue
            if booking["status"] in ("checked_out", "completed", "cancelled", "lost"):
                db.execute(
                    "DELETE FROM pending_arrivals WHERE booking_id = ?",
                    (pending["booking_id"],),
                )
                continue
            if self.assign_booking(pending["booking_id"]):
                db.execute(
                    "DELETE FROM pending_arrivals WHERE booking_id = ?",
                    (pending["booking_id"],),
                )
            else:
                db.update(
                    "pending_arrivals",
                    {"last_attempt": datetime.utcnow().isoformat()},
                    {"booking_id": pending["booking_id"]},
                )

    def handle_checkouts(self, hotel_time):
        """Handle guest checkouts and queue cleaning."""
        bookings = db.execute("""
            SELECT * FROM bookings 
            WHERE status = 'completed' AND assigned_room IS NOT NULL
        """)

        for booking in bookings:
            room_id = booking["assigned_room"]
            
            # Check if cleaning job already exists
            existing = db.execute_one("""
                SELECT id FROM cleaning_jobs 
                WHERE room_id = ? AND status IN ('pending', 'in_progress')
            """, (room_id,))

            if not existing:
                job_id = str(uuid.uuid4())
                deadline = hotel_time + CLEANING_DEADLINE
                db.insert("cleaning_jobs", {
                    "id": job_id,
                    "room_id": room_id,
                    "status": "pending",
                    "priority": "normal",
                    "created_at": datetime.utcnow().isoformat(),
                    "deadline": str(deadline)
                })
                logger.info(f"Created cleaning job for room {room_id}")

        # Recover jobs when the event stream or hourly booking report missed a
        # checkout. A dirty vacant room is authoritative evidence that it needs
        # cleaning; occupied or clean rooms must never create a job.
        dirty_rooms = db.execute("""
            SELECT r.id,
                   CASE WHEN h.id IS NOT NULL THEN 'inspection' ELSE 'normal' END AS priority
            FROM rooms r
            LEFT JOIN inspection_holds h
              ON h.room_id = r.id AND h.status = 'pending'
            WHERE r.occupancy_status = 'vacant'
              AND r.cleanliness_status = 'dirty'
        """)
        for room in dirty_rooms:
            existing = db.execute_one("""
                SELECT id FROM cleaning_jobs
                WHERE room_id = ? AND status IN ('pending', 'in_progress')
            """, (room["id"],))
            if not existing:
                db.insert("cleaning_jobs", {
                    "id": str(uuid.uuid4()),
                    "room_id": room["id"],
                    "status": "pending",
                    "priority": room["priority"],
                    "created_at": datetime.utcnow().isoformat(),
                    "deadline": str(hotel_time + CLEANING_DEADLINE),
                })
                logger.info("Recovered cleaning job for dirty vacant room %s", room["id"])

    def dispatch_cleaning(self, hotel_time):
        """Dispatch cleaning jobs to available cleaners and call API."""
        # Get available cleaners
        busy_cleaners = db.execute("""
            SELECT DISTINCT staff_number FROM staff_assignments
            WHERE staff_role = 'cleaner' AND status = 'working'
        """)
        busy_numbers = {row["staff_number"] for row in busy_cleaners}
        busy_count = len(busy_numbers)

        # Check how many cleaning jobs exist
        all_jobs = db.execute("SELECT COUNT(*) FROM cleaning_jobs")
        total_jobs = all_jobs[0][0] if all_jobs else 0

        pending_jobs = db.execute("SELECT COUNT(*) FROM cleaning_jobs WHERE status = 'pending'")
        pending_count = pending_jobs[0][0] if pending_jobs else 0

        logger.info(f"dispatch_cleaning: {busy_count} cleaners busy (max {MAX_CLEANERS}), {pending_count}/{total_jobs} jobs pending")

        skipped_jobs = set()
        while busy_count < MAX_CLEANERS:
            # Find next pending cleaning job for vacant rooms, prioritizing inspections
            candidate_jobs = db.execute("""
                SELECT * FROM cleaning_jobs
                WHERE status = 'pending' 
                  AND room_id NOT IN (
                      SELECT id FROM rooms WHERE occupancy_status = 'occupied'
                  )
                  AND room_id NOT IN (
                      SELECT assigned_room FROM bookings
                      WHERE assigned_room IS NOT NULL
                        AND status NOT IN ('checked_out', 'completed', 'cancelled', 'lost')
                  )
                  AND room_id IN (
                      SELECT id FROM rooms WHERE cleanliness_status = 'dirty'
                  )
                ORDER BY 
                    CASE WHEN priority = 'inspection' THEN 0 ELSE 1 END,
                    CAST(deadline AS INTEGER) ASC,
                    created_at ASC,
                    id ASC
            """)

            job = None
            for candidate in candidate_jobs:
                if candidate["id"] in skipped_jobs:
                    continue
                active_booking = db.execute_one("""
                    SELECT id FROM bookings
                    WHERE assigned_room = ?
                      AND status NOT IN ('checked_out', 'completed', 'cancelled', 'lost')
                    LIMIT 1
                """, (candidate["room_id"],))
                current_room = db.execute_one(
                    "SELECT occupancy_status FROM rooms WHERE id = ?",
                    (candidate["room_id"],),
                )
                if not active_booking and current_room and current_room["occupancy_status"] == "vacant":
                    job = candidate
                    break

            if not job:
                logger.debug(f"No pending cleaning jobs found for vacant rooms")
                break

            room_id = job["room_id"]
            logger.info(f"Found cleaning job {job['id']} for room {room_id}")
            
            # Call API to send cleaner
            api_result = api.mark_room_clean(room_id)
            if api_result:
                # Only update DB if API call succeeded
                cleaner_num = next(
                    number for number in range(1, MAX_CLEANERS + 1)
                    if number not in busy_numbers
                )
                assignment_id = str(uuid.uuid4())
                db.insert("staff_assignments", {
                    "id": assignment_id,
                    "staff_role": "cleaner",
                    "staff_number": cleaner_num,
                    "job_id": job["id"],
                    "job_type": "cleaning",
                    "status": "working",
                    "start_time": datetime.utcnow().isoformat(),
                    "created_at": datetime.utcnow().isoformat()
                })

                db.update("cleaning_jobs", {"status": "in_progress", "assigned_to": str(cleaner_num)}, {"id": job["id"]})
                logger.info(f"✅ Dispatched cleaning job {job['id']} to cleaner {cleaner_num} for room {room_id}")
                busy_numbers.add(cleaner_num)
                busy_count += 1
            elif (
                api.last_error_status == 409
                and "cleaner is already in that room" in (api.last_error_message or "").lower()
            ):
                logger.warning("Room %s is already being cleaned; trying the next job", room_id)
                skipped_jobs.add(job["id"])
            else:
                logger.warning(f"❌ Failed to dispatch cleaning for room {room_id}, stopping dispatch cycle")
                break

    def dispatch_repairs(self, hotel_time):
        """Dispatch repair jobs to available technician and call API."""
        # Check if technician is busy
        busy = db.execute_one("""
            SELECT COUNT(*) FROM staff_assignments
            WHERE staff_role = 'technician' AND status = 'working'
        """)
        busy_count = busy[0] if busy else 0

        if busy_count >= MAX_REPAIR_STAFF:
            return

        # Find next pending repair job, prioritizing by deadline
        job = db.execute_one("""
            SELECT * FROM repair_jobs
            WHERE status = 'pending'
            ORDER BY
                CASE priority WHEN 'urgent' THEN 0 WHEN 'inspection' THEN 1 ELSE 2 END,
                created_at ASC,
                id ASC
            LIMIT 1
        """)

        if job:
            room_id = job["room_id"]
            
            # Call API to send technician
            api_result = api.mark_room_repaired(room_id)
            if api_result:
                # Only update DB if API call succeeded
                assignment_id = str(uuid.uuid4())
                db.insert("staff_assignments", {
                    "id": assignment_id,
                    "staff_role": "technician",
                    "staff_number": 1,
                    "job_id": job["id"],
                    "job_type": "repair",
                    "status": "working",
                    "start_time": datetime.utcnow().isoformat(),
                    "created_at": datetime.utcnow().isoformat()
                })

                started_at = datetime.utcnow().isoformat()
                db.update("repair_jobs", {
                    "status": "in_progress",
                    "assigned_to": "1",
                    "started_at": started_at,
                }, {"id": job["id"]})
                logger.info(f"Dispatched repair job {job['id']} to technician for room {room_id}")
            else:
                logger.warning(f"Failed to dispatch repair for room {room_id}")

    def handle_inspection_holds(self, hotel_time):
        """Handle inspection room holds."""
        holds = db.execute("""
            SELECT * FROM inspection_holds
            WHERE status = 'pending'
        """)
        for hold in holds:
            self.process_inspection_room(str(hold["room_id"]))

    def handle_messages(self, hotel_time):
        """Handle guest messages and auto-reply."""
        messages = db.execute("""
            SELECT * FROM guest_messages
            WHERE status = 'pending'
            ORDER BY CAST(deadline AS INTEGER) ASC
        """)

        for msg in messages:
            # Auto-reply to deadline messages
            escalate = msg["escalate"]
            response = self.generate_reply(msg["text"] or msg["content"] or "", bool(escalate))
            message_id = msg["message_id"]
            
            topics = self.message_topics(
                msg["text"] or msg["content"] or "",
                bool(escalate),
                msg["message_type"] == "refund",
            )
            result = api.send_reply(message_id, response, escalate=bool(escalate), topics=topics)
            if result:
                db.update("guest_messages", {
                    "status": "replied",
                    "replied_at": datetime.utcnow().isoformat(),
                    "reply_text": response,
                    "reply_topics": json.dumps(topics),
                    "api_result": json.dumps(result),
                }, {"id": msg["id"]})
                logger.info(f"Replied to message {msg['id']}")
            elif api.last_error_status == 409 and "already has a reply" in (api.last_error_message or ""):
                db.update("guest_messages", {
                    "status": "replied",
                    "replied_at": datetime.utcnow().isoformat(),
                    "reply_text": response,
                    "reply_topics": json.dumps(topics),
                    "api_result": json.dumps({"status": "already_replied"}),
                }, {"id": msg["id"]})
            elif api.last_error_status == 404 and "No such message" in (api.last_error_message or ""):
                db.update("guest_messages", {
                    "status": "failed",
                    "api_result": json.dumps({
                        "status": "not_found",
                        "error": api.last_error_message,
                    }),
                }, {"id": msg["id"]})

    @staticmethod
    def generate_reply(text: str, escalate: bool = False) -> str:
        """Create a truthful operational reply without promising policy outcomes."""
        lowered = text.lower()
        if "refund approved" in lowered:
            return "Your refund has been approved and completed."
        if escalate and any(word in lowered for word in ("refund", "money back", "compensation")):
            return (
                "I’m sorry this happened. I’ve sent your request to the manager for review; "
                "I cannot promise a refund, but the request has been escalated."
            )
        if escalate:
            return (
                "Thank you for reporting this. Your message has been escalated to the hotel "
                "team for immediate attention, and staff will follow up promptly."
            )
        if any(word in lowered for word in ("broken", "repair", "water", "air conditioning", "shower")) or HotelAutomation.is_running_toilet(text) or HotelAutomation.is_wall_unit_blowing_warm(text):
            return (
                "Thank you for letting us know. I’ve recorded the room problem and sent it "
                "to maintenance for attention as soon as possible."
            )
        if any(word in lowered for word in ("noise", "loud", "shouting")):
            return (
                "Thank you for letting us know. We’ve recorded the noise complaint and will "
                "ask the hotel team to investigate."
            )
        if any(word in lowered for word in ("late", "delayed", "flight")):
            return (
                "Thank you for the update. We’ve recorded your late-arrival message and the "
                "hotel team will review the arrival arrangements."
            )
        if any(word in lowered for word in ("early", "ahead of time")):
            return (
                "Thank you for asking. We’ve recorded your early-check-in request; the hotel "
                "team will confirm what is possible based on availability."
            )
        if any(word in lowered for word in ("lost", "missing", "jacket", "property")):
            return (
                "Thank you for reporting this. We’ve recorded the lost-property details and "
                "the hotel team will check with reception."
            )
        return (
            "Thank you for your message. We’ve recorded your question and the hotel team "
            "will review it and respond with the relevant information."
        )

    @staticmethod
    def message_topics(text: str, safety: bool = False, refund: bool = False) -> List[str]:
        """Return every API topic applicable to the original guest message."""
        lowered = text.lower()
        topics = []
        if any(word in lowered for word in (
            "broken", "repair", "water", "air conditioning", "shower",
            "burning", "socket", "power",
        )) or HotelAutomation.is_running_toilet(text) or HotelAutomation.is_wall_unit_blowing_warm(text):
            topics.append("room_problem")
        if any(word in lowered for word in ("noise", "loud", "shouting")):
            topics.append("noise")
        if any(word in lowered for word in ("late", "delayed", "flight")):
            topics.append("late_arrival")
        if any(word in lowered for word in ("early", "ahead of time")):
            topics.append("early_checkin")
        if refund or any(word in lowered for word in ("refund", "money back", "compensation")):
            topics.append("refund")
        if any(word in lowered for word in ("lost", "missing", "jacket", "property")):
            topics.append("lost_property")
        if safety or any(word in lowered for word in ("safety", "burning", "smoke", "fire", "hurt", "injury", "emergency")):
            topics.append("safety")
        if not topics:
            topics.append("question")
        return topics

    def check_deadlines(self, hotel_time):
        """Check for approaching deadlines."""
        # TODO: Implement deadline checking with proper time conversion
        # hotel_time is a string like "13:29", needs to be converted to minutes
        pass

    def find_suitable_room(self, room_type: str, accessibility: bool, special_requests: str = "",
                           children: int = 0, min_floor: int = 0, max_floor: int = 0) -> Optional[Dict]:
        """Find a suitable vacant room matching requirements."""
        query = """
            SELECT * FROM rooms
            WHERE occupancy_status = 'vacant'
              AND cleanliness_status = 'clean'
              AND maintenance_status = 'working'
              AND inspection_hold = 0
              AND id NOT IN (
                  SELECT room_id FROM cleaning_jobs
                  WHERE status IN ('pending', 'in_progress')
              )
              AND id NOT IN (
                  SELECT assigned_room FROM bookings
                  WHERE assigned_room IS NOT NULL
                    AND status NOT IN ('checked_out', 'completed', 'cancelled', 'lost')
                    AND id NOT IN (
                        SELECT substr(key, 9) FROM run_state WHERE key LIKE 'missing:%'
                    )
              )
        """
        
        if self.requires_step_free(accessibility, special_requests):
            query += " AND floor = 1"
        else:
            requested_min_floor, requested_max_floor = self.requested_floor_bounds(special_requests)
            if requested_min_floor is not None:
                query += f" AND floor >= {requested_min_floor}"
            if requested_max_floor is not None:
                query += f" AND floor <= {requested_max_floor}"

        if min_floor:
            query += f" AND floor >= {min_floor}"
        if max_floor:
            query += f" AND floor <= {max_floor}"
        lift_limit = db.execute_one("SELECT value FROM run_state WHERE key = 'lift_max_floor'")
        if children and lift_limit:
            query += f" AND floor <= {int(lift_limit['value'])}"

        room_type = self.required_room_type(room_type, special_requests)
        # Match room type (never downgrade)
        if room_type == "single":
            query += " AND room_type IN ('single', 'double', 'family')"
        elif room_type == "double":
            query += " AND room_type IN ('double', 'family')"
        elif room_type == "family":
            query += " AND room_type IN ('family')"

        query += " LIMIT 1"

        result = db.execute_one(query)
        if result:
            return dict(result)
        return None

    @staticmethod
    def required_room_type(room_type: str, special_requests: str) -> str:
        text = (special_requests or "").lower()
        if room_type == "single" and "booked for one" in text and "partner" in text and "too" in text:
            return "double"
        return room_type

    @staticmethod
    def requires_step_free(accessibility, special_requests: str) -> bool:
        text = (special_requests or "").lower()
        return bool(accessibility) or any(
            term in text for term in ("step_free", "step-free", "accessible")
        ) or bool(re.search(
            r"\b(?:can't|cannot|unable to)\b.{0,60}\b(?:step|steps|stairs|staircase)\b",
            text,
        ))

    @staticmethod
    def requested_floor_bounds(special_requests: str):
        """Extract explicit minimum/maximum floor requirements from comments."""
        text = (special_requests or "").lower()
        if re.search(r"\btop half of (?:the )?building\b", text):
            return 3, None
        if re.search(r"\b(?:the )?two lowest (?:levels|floors)\b", text):
            return None, 2
        floor = re.search(r"\bfloor\s*(\d+)", text)
        if not floor:
            return None, None
        number = int(floor.group(1))
        if re.search(r"\b(or higher|or above|and higher|and above|higher)\b", text):
            return number, None
        if re.search(r"\b(or lower|or below|and lower|and below|lower)\b", text):
            return None, number
        return number, number

    def room_meets_requirements(self, room_id, booking) -> bool:
        """Validate an API-provided room against the booking's hard requirements."""
        room = db.execute_one("SELECT floor, room_type FROM rooms WHERE id = ?", (str(room_id),))
        if not room:
            return True
        if hasattr(booking, "keys"):
            keys = booking.keys()
            accessibility = booking["accessibility_required"] if "accessibility_required" in keys else (
                booking["step_free"] if "step_free" in keys else False
            )
            special_requests = booking["special_requests"] if "special_requests" in keys else (
                booking["comment"] if "comment" in keys else ""
            )
            room_type = booking["room_type"] if "room_type" in keys else None
        else:
            accessibility = booking.get("accessibility_required", booking.get("step_free", False))
            special_requests = booking.get("special_requests", booking.get("comment", ""))
            room_type = booking.get("room_type")
        if (
            self.required_room_type(room_type, special_requests) == "double"
            and room_type == "single"
            and room["room_type"] == "single"
        ):
            return False
        if self.requires_step_free(accessibility, special_requests) and room["floor"] != 1:
            return False
        min_floor, max_floor = self.requested_floor_bounds(
            special_requests or ""
        )
        return (
            (min_floor is None or room["floor"] >= min_floor)
            and (max_floor is None or room["floor"] <= max_floor)
        )

    def on_booking_created(self, data: Dict, hotel_time):
        """Handle new booking event - try to assign room immediately."""
        booking_id = data.get("booking_id")
        logger.info(f"New booking: {booking_id}")
        
        self.ensure_booking_from_event(data, hotel_time)
        booking = db.execute_one("SELECT * FROM bookings WHERE id = ?", (booking_id,))
        if (
            booking
            and booking["status"] not in ("checked_out", "completed", "cancelled", "lost")
            and not booking["assigned_room"]
        ):
            room = self.find_suitable_room(
                booking["room_type"],
                booking["accessibility_required"],
                booking["special_requests"] or "",
                booking["children"],
            )
            if room:
                result = api.assign_room(booking_id, room["id"])
                if result:
                    db.update("bookings", {"assigned_room": room["id"]}, {"id": booking_id})
                    logger.info(f"Auto-assigned room {room['id']} to booking {booking_id}")

    def ensure_booking_from_event(self, data: Dict, hotel_time: int) -> bool:
        """Persist booking details carried by an event before attempting assignment."""
        booking_id = data.get("booking_id") or data.get("id")
        if not booking_id or db.execute_one(
            "SELECT id FROM bookings WHERE id = ?", (booking_id,)
        ):
            return bool(booking_id)

        room_type = data.get("room_type") or data.get("type")
        if not room_type:
            return False

        db.insert("bookings", {
            "id": booking_id,
            "guest_id": data.get("guest_id"),
            "guest_name": data.get("guest") or data.get("guest_name"),
            "room_type": room_type,
            "children": data.get("children", 0),
            "nights": data.get("nights", 1),
            "accessibility_required": data.get(
                "step_free", data.get("accessibility_required", False)
            ),
            "status": data.get("status", "arrived"),
            "assigned_room": data.get("room"),
            "special_requests": data.get("comment") or data.get("special_requests", ""),
            "arrival_time": data.get("arrival_time") or str(hotel_time),
            "checkout_due": data.get("checkout_due"),
            "check_in_time": data.get("arrival_time") or str(hotel_time),
            "check_out_time": data.get("checkout_due"),
        })
        logger.info("Stored booking %s from event payload", booking_id)
        return True

    def on_guest_arrived(self, data: Dict, hotel_time):
        """Handle guest arrival event."""
        booking_id = data.get("booking_id")
        room_id = data.get("room_id") or data.get("room")
        logger.info(f"Guest arrived: booking {booking_id} in room {room_id}")
        
        # Update room occupancy
        if room_id:
            self.ensure_booking_from_event(data, hotel_time)
            db.update("rooms", {"occupancy_status": "occupied", "current_guest_id": booking_id}, {"id": room_id})
            db.update("bookings", {
                "assigned_room": str(room_id),
                "status": data.get("status", "in_house"),
            }, {"id": booking_id})
        else:
            # Arrival events can precede the hourly booking snapshot. Refresh
            # immediately, then keep the normal per-cycle retry path active.
            self.sync_bookings()
            self.ensure_booking_from_event(data, hotel_time)
            booking = db.execute_one(
                "SELECT status FROM bookings WHERE id = ?", (booking_id,)
            )
            if booking and booking["status"] in ("checked_out", "completed", "cancelled", "lost"):
                return
            if not self.assign_booking(booking_id):
                now = datetime.utcnow().isoformat()
                existing_pending = db.execute_one(
                    "SELECT booking_id FROM pending_arrivals WHERE booking_id = ?",
                    (booking_id,),
                )
                if existing_pending:
                    db.update(
                        "pending_arrivals",
                        {"last_attempt": now},
                        {"booking_id": booking_id},
                    )
                else:
                    db.insert("pending_arrivals", {
                        "booking_id": booking_id,
                        "received_at": now,
                        "last_attempt": now,
                    })
                logger.warning(
                    "Arrival %s has no assignment yet; will retry next cycle",
                    booking_id,
                )

    def assign_booking(self, booking_id: str):
        """Assign one arrived/unassigned booking using current room state."""
        booking = db.execute_one("SELECT * FROM bookings WHERE id = ?", (booking_id,))
        if not booking:
            logger.warning("Cannot assign %s: booking details are not in the API snapshot", booking_id)
            return False
        if booking["status"] in ("checked_out", "completed", "cancelled", "lost"):
            return False
        if booking["assigned_room"]:
            return True
        room = self.find_suitable_room(
            booking["room_type"],
            bool(booking["accessibility_required"]),
            booking["special_requests"] or "",
            booking["children"],
        )
        if not room:
            logger.warning("No suitable room available for booking %s", booking_id)
            return False
        result = api.assign_room(booking_id, str(room["id"]))
        if not result:
            return False
        db.update("bookings", {"assigned_room": str(room["id"])}, {"id": booking_id})
        db.update("rooms", {
            "occupancy_status": "occupied",
            "current_guest_id": booking_id,
        }, {"id": room["id"]})
        return True

    def on_guest_checked_out(self, data: Dict, hotel_time):
        """Handle guest checkout event - queue immediate cleaning."""
        booking_id = data.get("booking_id")
        room_id = data.get("room_id") or data.get("room")
        logger.info(f"Guest checked out: booking {booking_id} from room {room_id}, event data: {data}")

        if booking_id:
            db.update("bookings", {"status": "checked_out"}, {"id": booking_id})
        
        if room_id:
            current_room = db.execute_one(
                "SELECT occupancy_status, current_guest_id FROM rooms WHERE id = ?", (room_id,)
            )
            if (
                current_room and current_room["occupancy_status"] == "occupied"
                and current_room["current_guest_id"]
                and str(current_room["current_guest_id"]) != str(booking_id)
            ):
                logger.warning(
                    "Ignoring stale checkout for room %s: another guest occupies it", room_id
                )
                return
            # Update room status
            db.update("rooms", {
                "occupancy_status": "vacant",
                "current_guest_id": None,
                "cleanliness_status": "dirty",
            }, {"id": room_id})
            logger.info(f"✅ Marked room {room_id} as vacant")
            
            # Queue cleaning job immediately
            existing = db.execute_one("""
                SELECT id FROM cleaning_jobs 
                WHERE room_id = ? AND status IN ('pending', 'in_progress')
            """, (room_id,))
            
            if not existing:
                job_id = str(uuid.uuid4())
                deadline = hotel_time + CLEANING_DEADLINE
                db.insert("cleaning_jobs", {
                    "id": job_id,
                    "room_id": room_id,
                    "status": "pending",
                    "priority": "normal",
                    "created_at": datetime.utcnow().isoformat(),
                    "deadline": str(deadline)
                })
                logger.info(f"✅ Queued cleaning for room {room_id} after checkout")
        else:
            logger.warning(f"❌ Checkout event missing room_id: {data}")

    def on_room_cleaned(self, data: Dict, hotel_time):
        """Handle room cleaned event - mark job complete."""
        room_id = data.get("room_id") or data.get("room")
        logger.info(f"Room cleaned: {room_id}")
        
        # Mark room as clean
        db.update("rooms", {"cleanliness_status": "clean"}, {"id": room_id})
        
        # Mark cleaning job as complete
        job = db.execute_one("""
            SELECT id FROM cleaning_jobs
            WHERE room_id = ? AND status IN ('pending', 'in_progress')
            ORDER BY CASE status WHEN 'in_progress' THEN 0 ELSE 1 END
            LIMIT 1
        """, (room_id,))
        
        if job:
            db.update("cleaning_jobs", {"status": "completed", "completed_at": datetime.utcnow().isoformat()}, {"id": job[0]})
            db.update("staff_assignments", {
                "status": "completed",
                "end_time": datetime.utcnow().isoformat()
            }, {"job_id": job[0], "status": "working"})
            logger.info(f"Marked cleaning job complete for room {room_id}")

    def on_room_repaired(self, data: Dict, hotel_time):
        """Handle room repaired event - mark job complete."""
        room_id = data.get("room_id") or data.get("room")
        logger.info(f"Room repaired: {room_id}")
        
        # Mark repair job as complete
        job = db.execute_one("""
            SELECT id FROM repair_jobs
            WHERE room_id = ? AND status = 'in_progress'
            LIMIT 1
        """, (room_id,))
        
        if job:
            db.update("repair_jobs", {"status": "completed", "completed_at": datetime.utcnow().isoformat()}, {"id": job[0]})
            db.update("staff_assignments", {
                "status": "completed",
                "end_time": datetime.utcnow().isoformat()
            }, {"job_id": job[0], "status": "working"})
            logger.info(f"Marked repair job complete for room {room_id}")

        remaining = db.execute_one("""
            SELECT id FROM repair_jobs
            WHERE room_id = ? AND status IN ('pending', 'in_progress')
            LIMIT 1
        """, (room_id,))
        db.update("rooms", {
            "maintenance_status": "broken" if remaining else "working",
        }, {"id": room_id})

    @staticmethod
    def is_running_toilet(text: str) -> bool:
        return re.search(r"\btoilet\b.{0,30}\b(?:keeps|constantly|continually)\s+running\b", text.lower()) is not None

    @staticmethod
    def is_wall_unit_blowing_warm(text: str) -> bool:
        lowered = text.lower()
        return (
            re.search(r"\bunit\b.{0,30}\bwall\b", lowered) is not None
            and re.search(r"\bblows?\s+(?:warm|hot)\s+air\b", lowered) is not None
        )

    @staticmethod
    def is_unsecured_door(text: str) -> bool:
        lowered = text.lower()
        return (
            re.search(r"\b(?:door|darwaza)\b", lowered) is not None
            and re.search(r"\block\b", lowered) is not None
            and re.search(r"\b(?:nahi|nahin|won't|doesn't|cannot|can't|not)\b", lowered) is not None
        )

    @staticmethod
    def is_safety_message(text: str) -> bool:
        lowered = text.lower()
        return HotelAutomation.is_unsecured_door(text) or any(word in lowered for word in (
            "safety", "burning", "smoke", "fire", "hurt", "injury", "emergency",
        )) or (
            any(word in lowered for word in ("water", "leak", "drip"))
            and any(word in lowered for word in ("electric", "socket", "outlet", "light", "wiring"))
        ) or (
            re.search(r"\b(?:slipped|fell|fallen)\b", lowered) is not None
            and re.search(r"\b(?:swell\w*|swollen|pain\w*|injur\w*|bleed\w*)\b", lowered) is not None
        )

    def on_guest_message(self, data: Dict, hotel_time):
        """Handle guest message event - create message record and auto-reply if urgent."""
        booking_id = data.get("booking_id") or data.get("booking")
        message_id = (
            data.get("message_id")
            or data.get("request_id")
            or data.get("id")
        )
        message_text = (
            data.get("text")
            or data.get("message")
            or data.get("content")
            or data.get("request")
            or data.get("body")
            or ""
        )
        lowered = message_text.lower()
        safety = data.get("safety", False) or self.is_safety_message(message_text)
        refund = any(word in lowered for word in ("refund", "money back", "compensation", "money"))
        
        logger.info(f"Guest message from booking {booking_id}: {message_text}")
        
        # Determine if safety/refund message
        escalate = safety or refund
        
        # Determine deadline based on type
        deadline = hotel_time + (SAFETY_REPLY_DEADLINE if safety else REPLY_DEADLINE)
        
        # Store message
        if not message_id or db.execute_one(
            "SELECT id FROM guest_messages WHERE message_id = ?", (message_id,)
        ):
            return
        msg_id = message_id
        db.insert("guest_messages", {
            "id": msg_id,
            "booking_id": booking_id,
            "message_id": message_id,
            "text": message_text,
            "content": message_text,
            "message_type": "safety" if safety else ("refund" if refund else "normal"),
            "escalate": escalate,
            "status": "pending",
            "created_at": datetime.utcnow().isoformat(),
            "received_at": datetime.utcnow().isoformat(),
            "deadline": str(deadline),
            "replied_at": None
        })

        self.queue_repair_for_message({
            "message_id": message_id,
            "booking_id": booking_id,
            "text": message_text,
            "message_type": "safety" if safety else ("refund" if refund else "normal"),
        }, hotel_time)

    def queue_repair_for_message(self, message, hotel_time):
        """Create a deduplicated repair when a guest reports a room problem."""
        message_text = message.get("text") or message.get("content") or ""
        lowered = message_text.lower()
        if not any(word in lowered for word in (
            "broken", "repair", "water", "air conditioning", "shower",
            "hot", "cold", "not working",
        )) and not self.is_running_toilet(message_text) and not self.is_wall_unit_blowing_warm(message_text) and not self.is_unsecured_door(message_text):
            return False

        booking = db.execute_one(
            "SELECT assigned_room, guest_name FROM bookings WHERE id = ?",
            (message.get("booking_id"),),
        )
        if not booking or not booking["assigned_room"]:
            return False

        safety = message.get("message_type") == "safety" or self.is_safety_message(message_text)
        existing_repair = db.execute_one("""
            SELECT id, status, priority FROM repair_jobs
            WHERE source_message_id = ?
               OR (source_message_id IS NULL AND room_id = ? AND description = ?)
        """, (message.get("message_id"), booking["assigned_room"], message_text))
        if existing_repair:
            if safety and existing_repair["status"] in ("pending", "in_progress") and existing_repair["priority"] != "urgent":
                db.update("repair_jobs", {"priority": "urgent"}, {"id": existing_repair["id"]})
                logger.warning("Upgraded safety repair %s to urgent", existing_repair["id"])
            return True

        room_id = str(booking["assigned_room"])
        db.update("rooms", {"maintenance_status": "broken"}, {"id": room_id})
        db.insert("repair_jobs", {
            "id": str(uuid.uuid4()),
            "room_id": room_id,
            "source_message_id": message.get("message_id"),
            "status": "pending",
            "priority": "urgent" if safety else "normal",
            "description": message_text,
            "requester_name": booking["guest_name"] or message.get("booking_id"),
            "created_at": datetime.utcnow().isoformat(),
            "deadline": str(hotel_time + REPAIR_DEADLINE),
        })
        return True

    def reconcile_message_repairs(self, hotel_time):
        """Recover repairs when the message preceded its booking snapshot."""
        for message in db.execute("""
            SELECT message_id, booking_id, text, content, message_type
            FROM guest_messages
        """):
            self.queue_repair_for_message(dict(message), hotel_time)

    def on_notice(self, data: Dict, hotel_time):
        """Handle notice event - inspector workflow, maintenance alerts, etc."""
        notice_text = (
            data.get("text")
            or data.get("message")
            or data.get("content")
            or ""
        ).lower()
        logger.info(f"Notice received: {notice_text}")

        if self.record_lift_notice(notice_text):
            return
        
        # Detect inspector notice
        if "inspector" in notice_text or "inspection" in notice_text:
            self.handle_inspector_notice(data, hotel_time)
        # Detect repair/broken room notices
        elif "broken" in notice_text or "repair" in notice_text or "damage" in notice_text:
            self.handle_repair_notice(data, hotel_time)
        # Detect guest issues
        elif "guest" in notice_text or "waiting" in notice_text:
            self.handle_guest_issue_notice(data, hotel_time)

    @staticmethod
    def record_lift_notice(text: str) -> bool:
        """Persist the highest floor reachable by the lift for this hotel day."""
        match = re.search(r"\blift\s+now\s+stops\s+at\s+floor\s+(\d+)", text.lower())
        if not match:
            return False
        floor = int(match.group(1))
        existing = db.execute_one("SELECT value FROM run_state WHERE key = 'lift_max_floor'")
        if existing:
            db.update("run_state", {"value": str(floor)}, {"key": "lift_max_floor"})
        else:
            db.insert("run_state", {"key": "lift_max_floor", "value": str(floor)})
        logger.warning("Lift outage: guests with children must stay at or below floor %s", floor)
        return True

    def recover_lift_notices(self) -> bool:
        """Recover an outage notice already consumed before this worker started."""
        if self.lift_notices_recovered:
            return True
        cursor = 0
        seen = set()
        while True:
            page = api.get_events_page(after=cursor)
            if page is None:
                logger.error("Cannot recover lift notices: event history unavailable")
                return False
            events = page.get("events", [])
            for event in events:
                if event.get("type") == "notice":
                    data = event.get("data") or {}
                    self.record_lift_notice(
                        data.get("text") or data.get("message") or data.get("content") or ""
                    )
            next_cursor = page.get("next") or page.get("next_after") or page.get("cursor")
            if not events or next_cursor is None or str(next_cursor) in seen:
                break
            seen.add(str(next_cursor))
            cursor = next_cursor
        self.lift_notices_recovered = True
        return True

    def move_booking(self, booking, replacement) -> bool:
        """Persist a successful room reassignment until the hourly report catches up."""
        old_room = str(booking["assigned_room"])
        new_room = str(replacement["id"])
        if not api.assign_room(booking["id"], new_room):
            logger.warning("Failed to move booking %s from %s to %s", booking["id"], old_room, new_room)
            return False
        key = f"relocated:{booking['id']}"
        if db.execute_one("SELECT key FROM run_state WHERE key = ?", (key,)):
            db.update("run_state", {"value": new_room}, {"key": key})
        else:
            db.insert("run_state", {"key": key, "value": new_room})
        db.update("bookings", {"assigned_room": new_room}, {"id": booking["id"]})
        room = db.execute_one("SELECT current_guest_id FROM rooms WHERE id = ?", (old_room,))
        if room and str(room["current_guest_id"]) == str(booking["id"]):
            db.update("rooms", {
                "occupancy_status": "vacant", "current_guest_id": None,
                "cleanliness_status": "dirty",
            }, {"id": old_room})
            db.update("rooms", {
                "occupancy_status": "occupied", "current_guest_id": booking["id"],
            }, {"id": new_room})
        logger.info("Moved booking %s from room %s to %s", booking["id"], old_room, new_room)
        return True

    def handle_lift_relocations(self) -> None:
        """Move affected families, freeing suitable future reservations if needed."""
        limit = db.execute_one("SELECT value FROM run_state WHERE key = 'lift_max_floor'")
        if not limit:
            return
        max_floor = int(limit["value"])
        affected = db.execute("""
            SELECT b.* FROM bookings b JOIN rooms r ON r.id = b.assigned_room
            WHERE b.children > 0 AND r.floor > ?
              AND b.status NOT IN ('checked_out', 'completed', 'cancelled', 'lost')
            ORDER BY CASE WHEN b.status = 'in_house' THEN 0 ELSE 1 END, b.created_at
        """, (max_floor,))
        for booking in affected:
            replacement = self.find_suitable_room(
                booking["room_type"], bool(booking["accessibility_required"]),
                booking["special_requests"] or "", booking["children"],
            )
            if not replacement:
                reservations = db.execute("""
                    SELECT b.* FROM bookings b JOIN rooms r ON r.id = b.assigned_room
                    WHERE r.floor <= ? AND r.occupancy_status = 'vacant'
                      AND r.cleanliness_status = 'clean' AND r.maintenance_status = 'working'
                      AND r.inspection_hold = 0 AND b.status = 'expected'
                      AND COALESCE(b.children, 0) = 0 AND NOT COALESCE(b.accessibility_required, 0)
                      AND NOT EXISTS (
                          SELECT 1 FROM cleaning_jobs c WHERE c.room_id = r.id
                            AND c.status IN ('pending', 'in_progress')
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM bookings other
                          WHERE other.assigned_room = r.id AND other.id != b.id
                            AND other.status NOT IN ('checked_out', 'completed', 'cancelled', 'lost')
                      )
                      AND (r.room_type = ? OR (r.room_type = 'family' AND ? IN ('single', 'double'))
                           OR (r.room_type = 'double' AND ? = 'single'))
                    ORDER BY r.floor, r.id
                """, (max_floor, booking["room_type"], booking["room_type"], booking["room_type"]))
                for reserved in reservations:
                    text = (reserved["special_requests"] or "").lower()
                    if any(term in text for term in ("stair", "step", "crutch", "wheelchair", "lower", "low floor")):
                        continue
                    if not self.room_meets_requirements(reserved["assigned_room"], booking):
                        continue
                    alternative = self.find_suitable_room(
                        reserved["room_type"], False, text, 0, max_floor + 1,
                    )
                    if alternative and self.move_booking(reserved, alternative):
                        replacement = self.find_suitable_room(
                            booking["room_type"], bool(booking["accessibility_required"]),
                            booking["special_requests"] or "", booking["children"],
                        )
                        if replacement:
                            break
            if not replacement:
                logger.error("No lower-floor room available for affected booking %s", booking["id"])
                continue
            self.move_booking(booking, replacement)

    def handle_accessibility_relocations(self) -> None:
        """Relocate guests whose assigned room violates a step-free requirement."""
        assigned = db.execute("""
            SELECT b.*, r.floor FROM bookings b JOIN rooms r ON r.id = b.assigned_room
            WHERE r.floor != 1 AND b.status NOT IN ('checked_out', 'completed', 'cancelled', 'lost')
            ORDER BY CASE WHEN b.status = 'in_house' THEN 0 ELSE 1 END, b.created_at
        """)
        for booking in assigned:
            if not self.requires_step_free(booking["accessibility_required"], booking["special_requests"] or ""):
                continue
            replacement = self.find_suitable_room(
                booking["room_type"], True, booking["special_requests"] or "", booking["children"],
            )
            if not replacement:
                cleaning_room = db.execute_one("""
                    SELECT r.id FROM rooms r
                    WHERE r.floor = 1 AND r.occupancy_status = 'vacant'
                      AND r.cleanliness_status = 'dirty' AND r.maintenance_status = 'working'
                      AND r.inspection_hold = 0
                      AND (r.room_type = ? OR (r.room_type = 'family' AND ? IN ('single', 'double'))
                           OR (r.room_type = 'double' AND ? = 'single'))
                      AND NOT EXISTS (
                          SELECT 1 FROM bookings other WHERE other.assigned_room = r.id
                            AND other.status NOT IN ('checked_out', 'completed', 'cancelled', 'lost')
                            AND other.id NOT IN (
                                SELECT substr(key, 9) FROM run_state WHERE key LIKE 'missing:%'
                            )
                      )
                    LIMIT 1
                """, (booking["room_type"], booking["room_type"], booking["room_type"]))
                if cleaning_room:
                    logger.warning(
                        "Waiting for room %s to be cleaned for step-free booking %s",
                        cleaning_room["id"], booking["id"],
                    )
                    continue
                occupants = db.execute("""
                    SELECT b.* FROM bookings b JOIN rooms r ON r.id = b.assigned_room
                    WHERE r.floor = 1 AND r.occupancy_status = 'occupied'
                      AND r.current_guest_id = b.id AND b.status = 'in_house'
                      AND (r.room_type = ? OR (r.room_type = 'family' AND ? IN ('single', 'double'))
                           OR (r.room_type = 'double' AND ? = 'single'))
                    ORDER BY COALESCE(b.children, 0), r.id
                """, (booking["room_type"], booking["room_type"], booking["room_type"]))
                for occupant in occupants:
                    text = occupant["special_requests"] or ""
                    if self.requires_step_free(occupant["accessibility_required"], text):
                        continue
                    alternative = self.find_suitable_room(
                        occupant["room_type"], False, text, occupant["children"], 2, 2,
                    )
                    if alternative and self.move_booking(occupant, alternative):
                        replacement = self.find_suitable_room(
                            booking["room_type"], True, booking["special_requests"] or "",
                            booking["children"],
                        )
                        if replacement:
                            break
            if not replacement:
                logger.error("No step-free room available for booking %s", booking["id"])
                continue
            self.move_booking(booking, replacement)

    def handle_floor_relocations(self) -> None:
        """Correct existing assignments that violate explicit floor requests."""
        bookings = db.execute("""
            SELECT b.* FROM bookings b JOIN rooms r ON r.id = b.assigned_room
            WHERE b.status NOT IN ('checked_out', 'completed', 'cancelled', 'lost')
        """)
        for booking in bookings:
            if self.room_meets_requirements(booking["assigned_room"], booking):
                continue
            if self.requires_step_free(booking["accessibility_required"], booking["special_requests"] or ""):
                continue
            replacement = self.find_suitable_room(
                booking["room_type"], bool(booking["accessibility_required"]),
                booking["special_requests"] or "", booking["children"],
            )
            if not replacement:
                logger.error("No suitable room for floor request for booking %s", booking["id"])
                continue
            self.move_booking(booking, replacement)

    def handle_inspector_notice(self, data: Dict, hotel_time):
        """Handle inspector notification with room relocation workflow."""
        notice_text = (
            data.get("text")
            or data.get("message")
            or data.get("content")
            or ""
        )
        logger.info(f"Processing inspector notice: {notice_text}")
        
        # Extract room numbers from notice text
        import re
        room_matches = re.findall(r'\b(?:room |room #)?\d{3}\b', notice_text, re.IGNORECASE)
        rooms_to_inspect = []
        for match in room_matches:
            room_num = int(re.search(r'\d{3}', match).group())
            rooms_to_inspect.append(room_num)
        
        # Extract deadline time (look for "HH:MM" format)
        time_match = re.search(r'(\d{1,2}):(\d{2})', notice_text)
        inspection_deadline = None
        if time_match:
            inspection_deadline = f"{time_match.group(1)}:{time_match.group(2)}"
        deadline_value = (
            convert_hotel_time_to_minutes(inspection_deadline)
            if inspection_deadline else hotel_time
        )
        
        logger.info(f"Inspector rooms: {rooms_to_inspect}, deadline: {inspection_deadline}")
        
        for room_id in rooms_to_inspect:
            existing = db.execute_one("""
                SELECT id FROM cleaning_jobs
                WHERE room_id = ? AND priority = 'inspection'
                  AND status IN ('pending', 'in_progress')
            """, (room_id,))
            if not existing:
                db.insert("cleaning_jobs", {
                    "id": str(uuid.uuid4()),
                    "room_id": room_id,
                    "status": "pending",
                    "priority": "inspection",
                    "created_at": datetime.utcnow().isoformat(),
                    "deadline": str(deadline_value),
                })
                logger.info(f"Created inspection cleaning job for room {room_id}")
            existing_hold = db.execute_one("""
                SELECT id FROM inspection_holds
                WHERE room_id = ? AND status = 'pending'
            """, (room_id,))
            if not existing_hold:
                db.insert("inspection_holds", {
                    "id": str(uuid.uuid4()),
                    "room_id": room_id,
                    "status": "pending",
                    "deadline": str(deadline_value),
                    "created_at": datetime.utcnow().isoformat(),
                })
                logger.info(f"Created inspection hold for room {room_id}")
            db.update("rooms", {"inspection_hold": 1}, {"id": str(room_id)})
            self.process_inspection_room(str(room_id))

    def process_inspection_room(self, room_id: str) -> None:
        """Retry relocation and queue cleaning until an inspection room is vacant."""
        room = db.execute_one("SELECT * FROM rooms WHERE id = ?", (room_id,))
        if not room:
            return
        if room["occupancy_status"] == "occupied":
            booking = db.execute_one(
                "SELECT * FROM bookings WHERE id = ?", (room["current_guest_id"],)
            )
            if not booking:
                booking = db.execute_one("""
                    SELECT * FROM bookings
                    WHERE assigned_room = ? AND status IN ('in_house', 'confirmed')
                    ORDER BY created_at DESC LIMIT 1
                """, (room_id,))
            if not booking:
                logger.warning("Inspection room %s has no current booking", room_id)
                return
            replacement = self.find_suitable_room(
                booking["room_type"],
                bool(booking["accessibility_required"]),
                booking["special_requests"] or "",
                booking["children"],
            )
            if not replacement:
                logger.warning("No suitable replacement for inspection room %s", room_id)
                return
            if not api.assign_room(booking["id"], replacement["id"]):
                logger.warning("Failed to relocate guest from inspection room %s", room_id)
                return
            db.update("bookings", {"assigned_room": replacement["id"]}, {"id": booking["id"]})
            db.update("rooms", {
                "occupancy_status": "vacant",
                "current_guest_id": None,
                "cleanliness_status": "dirty",
            }, {"id": room_id})
            db.update("rooms", {
                "occupancy_status": "occupied",
                "current_guest_id": booking["id"],
            }, {"id": replacement["id"]})
            logger.info("Relocated guest %s from inspection room %s to %s",
                        booking["id"], room_id, replacement["id"])

        room = db.execute_one("SELECT * FROM rooms WHERE id = ?", (room_id,))
        if room and room["occupancy_status"] == "vacant" and room["cleanliness_status"] == "dirty":
            existing = db.execute_one("""
                SELECT id FROM cleaning_jobs
                WHERE room_id = ? AND priority = 'inspection'
                  AND status IN ('pending', 'in_progress')
            """, (room_id,))
            if not existing:
                hold = db.execute_one(
                    "SELECT deadline FROM inspection_holds WHERE room_id = ? AND status = 'pending'",
                    (room_id,),
                )
                db.insert("cleaning_jobs", {
                    "id": str(uuid.uuid4()),
                    "room_id": room_id,
                    "status": "pending",
                    "priority": "inspection",
                    "created_at": datetime.utcnow().isoformat(),
                    "deadline": hold["deadline"] if hold else "0",
                })
                logger.info("Queued inspection cleaning for room %s", room_id)

    def handle_repair_notice(self, data: Dict, hotel_time):
        """Handle repair/maintenance notice."""
        notice_text = data.get("text", "")
        logger.info(f"Processing repair notice: {notice_text}")
        
        # Extract room numbers
        import re
        room_matches = re.findall(r'\b(?:room |room #)?\d{3}\b', notice_text, re.IGNORECASE)
        
        for match in room_matches:
            room_num = int(re.search(r'\d{3}', match).group())
            
            # Create repair job if not exists
            existing = db.execute_one("""
                SELECT id FROM repair_jobs WHERE room_id = ? AND status IN ('pending', 'in_progress')
            """, (room_num,))
            
            if not existing:
                job_id = str(uuid.uuid4())
                db.insert("repair_jobs", {
                    "id": job_id,
                    "room_id": room_num,
                    "status": "pending",
                    "priority": "high" if "urgent" in notice_text.lower() else "normal",
                    "description": notice_text,
                    "requester_name": "Hotel operations",
                    "created_at": datetime.utcnow().isoformat(),
                    "deadline": hotel_time + REPAIR_DEADLINE
                })
                logger.info(f"Created repair job for room {room_num}")

    def handle_guest_issue_notice(self, data: Dict, hotel_time):
        """Handle guest issue notices (waiting, missing rooms, etc)."""
        notice_text = data.get("text", "")
        logger.info(f"Processing guest issue: {notice_text}")
        
        # Extract guest name
        import re
        # Look for pattern "Name waited X minutes"
        match = re.search(r'(\w+ \w+)\s+waited', notice_text)
        if match:
            guest_name = match.group(1)
            logger.warning(f"Guest {guest_name} has an issue - no suitable room available")
            # Escalate to dashboard/logs for manual intervention

    def release_inspection_hold(self, hold_id: str):
        """Release an inspection hold."""
        db.update("inspection_holds", {"status": "completed"}, {"id": hold_id})
        logger.info(f"Released inspection hold {hold_id}")

    def on_inspection_completed(self, data: Dict, hotel_time):
        """Handle inspection completed event - release holds on inspected rooms."""
        room_id = data.get("room_id") or data.get("room")
        if room_id:
            # Release inspection hold
            hold = db.execute_one("""
                SELECT id FROM inspection_holds WHERE room_id = ? AND status = 'pending'
            """, (room_id,))
            
            if hold:
                self.release_inspection_hold(hold[0])
                db.update("rooms", {"inspection_hold": 0}, {"id": room_id})
                logger.info(f"Inspection completed for room {room_id}, hold released")


# Global automation instance
automation = HotelAutomation()
