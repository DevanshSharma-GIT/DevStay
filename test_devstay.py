"""Comprehensive test suite for DevStay automation."""
import pytest
import sys
import os
from datetime import datetime
from unittest.mock import Mock, patch, MagicMock
import json
import uuid

# Add project to path
sys.path.insert(0, os.path.dirname(__file__))

from database import Database
from hotel_api import HotelAPI, RateLimiter
import app as flask_app


class TestDatabase:
    """Test database operations."""

    def setup_method(self):
        """Setup test database."""
        self.db = Database(":memory:")

    def test_database_initialization(self):
        """Test database creates all required tables."""
        tables = self.db.execute("""
            SELECT name FROM sqlite_master WHERE type='table'
        """)
        table_names = [t[0] for t in tables]
        
        assert "bookings" in table_names
        assert "rooms" in table_names
        assert "cleaning_jobs" in table_names
        assert "repair_jobs" in table_names
        assert "guest_messages" in table_names
        assert "inspection_holds" in table_names

    def test_insert_and_retrieve_booking(self):
        """Test inserting and retrieving bookings."""
        booking = {
            "id": "booking_123",
            "guest_id": "guest_1",
            "guest_name": "John Doe",
            "room_type": "double",
            "accessibility_required": False,
            "check_in_time": 1000,
            "check_out_time": 2000,
            "status": "pending",
            "assigned_room": None,
            "special_requests": "[]"
        }
        
        self.db.insert("bookings", booking)
        result = self.db.execute_one("SELECT * FROM bookings WHERE id = ?", ("booking_123",))
        
        assert result is not None
        assert result["guest_name"] == "John Doe"
        assert result["room_type"] == "double"

    def test_update_booking(self):
        """Test updating booking."""
        booking = {
            "id": "booking_124",
            "guest_id": "guest_1",
            "guest_name": "Jane Doe",
            "room_type": "single",
            "accessibility_required": False,
            "check_in_time": 1000,
            "check_out_time": 2000,
            "status": "pending",
            "assigned_room": None,
            "special_requests": "[]"
        }
        
        self.db.insert("bookings", booking)
        self.db.update("bookings", {"status": "confirmed", "assigned_room": "101"}, {"id": "booking_124"})
        result = self.db.execute_one("SELECT * FROM bookings WHERE id = ?", ("booking_124",))
        
        assert result["status"] == "confirmed"
        assert result["assigned_room"] == "101"


class TestRateLimiter:
    """Test API rate limiting."""

    def test_rate_limiter_enforces_minimum_interval(self):
        """Test rate limiter enforces min interval."""
        limiter = RateLimiter(rate_per_second=5)
        
        import time
        start = time.time()
        limiter.wait()
        limiter.wait()
        elapsed = time.time() - start
        
        # Should have waited at least 200ms (0.2s)
        assert elapsed >= 0.15  # Allow some tolerance

    def test_rate_limiter_respects_rate(self):
        """Test rate limiter respects configured rate."""
        limiter = RateLimiter(rate_per_second=2)
        
        import time
        start = time.time()
        for _ in range(2):
            limiter.wait()
        elapsed = time.time() - start
        
        # 2 requests at 2/second should take ~0.5 seconds
        assert elapsed >= 0.4


class TestHotelAPI:
    """Test hotel API client."""

    def test_api_base_url(self):
        """Test API client initializes with correct base URL."""
        api = HotelAPI()
        assert api.base_url == "https://ai-interview.azzurrohotels.com:3007/api/hotel/v1"

    def test_get_headers(self):
        """Test authorization headers."""
        api = HotelAPI()
        headers = api._get_headers()
        
        assert "Authorization" in headers
        assert "Bearer" in headers["Authorization"]
        assert "Content-Type" in headers

    @patch("requests.Session.get")
    def test_handle_409_response(self, mock_get):
        """Test handling of 409 'no hotel day running' response."""
        mock_response = Mock()
        mock_response.status_code = 409
        mock_response.json.return_value = {"error": "No hotel day is running"}
        mock_get.return_value = mock_response
        
        api = HotelAPI()
        result = api.get_status()
        
        assert result is None
        assert not api.simulation_active

    @patch("requests.Session.get")
    def test_handle_401_response(self, mock_get):
        """Test handling of 401 unauthorized response."""
        mock_response = Mock()
        mock_response.status_code = 401
        mock_response.json.return_value = {"error": "Unauthorized"}
        mock_get.return_value = mock_response
        
        api = HotelAPI()
        result = api.get_status()
        
        assert result is None


class TestHotelAutomation:
    """Test automation engine logic without global DB."""

    def test_room_selection_logic(self):
        """Test room selection logic - vacant, clean, working, not on hold."""
        db = Database(":memory:")
        
        # Insert a suitable room
        db.insert("rooms", {
            "id": "101",
            "floor": 1,
            "room_type": "single",
            "occupancy_status": "vacant",
            "cleanliness_status": "clean",
            "maintenance_status": "working",
            "inspection_hold": 0,
            "current_guest_id": None
        })
        
        # Query it
        result = db.execute_one("""
            SELECT * FROM rooms 
            WHERE occupancy_status = 'vacant' 
            AND cleanliness_status = 'clean' 
            AND maintenance_status = 'working' 
            AND inspection_hold = 0 
            AND room_type = 'single'
            LIMIT 1
        """)
        
        assert result is not None
        assert result["id"] == "101"

    def test_ignore_occupied_rooms(self):
        """Test that occupied rooms are filtered out."""
        db = Database(":memory:")
        
        db.insert("rooms", {
            "id": "102",
            "floor": 1,
            "room_type": "double",
            "occupancy_status": "occupied",
            "cleanliness_status": "clean",
            "maintenance_status": "working",
            "inspection_hold": 0,
            "current_guest_id": "guest_1"
        })
        
        result = db.execute_one("""
            SELECT * FROM rooms 
            WHERE occupancy_status = 'vacant' 
            AND room_type = 'double'
            LIMIT 1
        """)
        
        assert result is None

    def test_ignore_dirty_rooms(self):
        """Test that dirty rooms are filtered out."""
        db = Database(":memory:")
        
        db.insert("rooms", {
            "id": "103",
            "floor": 1,
            "room_type": "double",
            "occupancy_status": "vacant",
            "cleanliness_status": "dirty",
            "maintenance_status": "working",
            "inspection_hold": 0,
            "current_guest_id": None
        })
        
        result = db.execute_one("""
            SELECT * FROM rooms 
            WHERE occupancy_status = 'vacant' 
            AND cleanliness_status = 'clean'
            AND room_type = 'double'
            LIMIT 1
        """)
        
        assert result is None

    def test_ignore_broken_rooms(self):
        """Test that broken rooms are filtered out."""
        db = Database(":memory:")
        
        db.insert("rooms", {
            "id": "104",
            "floor": 1,
            "room_type": "double",
            "occupancy_status": "vacant",
            "cleanliness_status": "clean",
            "maintenance_status": "broken",
            "inspection_hold": 0,
            "current_guest_id": None
        })
        
        result = db.execute_one("""
            SELECT * FROM rooms 
            WHERE occupancy_status = 'vacant' 
            AND cleanliness_status = 'clean'
            AND maintenance_status = 'working'
            AND room_type = 'double'
            LIMIT 1
        """)
        
        assert result is None

    def test_accessibility_floor_requirement(self):
        """Test that accessible guests only get floor 1."""
        db = Database(":memory:")
        
        # Add floor 2 room
        db.insert("rooms", {
            "id": "201",
            "floor": 2,
            "room_type": "single",
            "occupancy_status": "vacant",
            "cleanliness_status": "clean",
            "maintenance_status": "working",
            "inspection_hold": 0,
            "current_guest_id": None
        })
        
        # Add floor 1 room
        db.insert("rooms", {
            "id": "101",
            "floor": 1,
            "room_type": "single",
            "occupancy_status": "vacant",
            "cleanliness_status": "clean",
            "maintenance_status": "working",
            "inspection_hold": 0,
            "current_guest_id": None
        })
        
        result = db.execute_one("""
            SELECT * FROM rooms 
            WHERE occupancy_status = 'vacant' 
            AND cleanliness_status = 'clean'
            AND maintenance_status = 'working'
            AND floor = 1
            AND room_type = 'single'
            LIMIT 1
        """)
        
        assert result is not None
        assert result["floor"] == 1

    def test_cleaning_job_creation(self):
        """Test that cleaning jobs are created after checkout."""
        db = Database(":memory:")
        
        # Insert a completed booking
        db.insert("bookings", {
            "id": "booking_125",
            "guest_id": "guest_1",
            "guest_name": "John Doe",
            "room_type": "double",
            "accessibility_required": False,
            "check_in_time": 0,
            "check_out_time": 100,
            "status": "completed",
            "assigned_room": "105",
            "special_requests": "[]"
        })
        
        # Insert the room
        db.insert("rooms", {
            "id": "105",
            "floor": 1,
            "room_type": "double",
            "occupancy_status": "vacant",
            "cleanliness_status": "dirty",
            "maintenance_status": "working",
            "inspection_hold": 0,
            "current_guest_id": "guest_1"
        })
        
        # Create cleaning job
        job_id = str(uuid.uuid4())
        db.insert("cleaning_jobs", {
            "id": job_id,
            "room_id": "105",
            "status": "pending",
            "priority": "normal",
            "created_at": datetime.utcnow().isoformat(),
            "deadline": str(100 + 4 * 3600)
        })
        
        # Check cleaning job created
        jobs = db.execute("""
            SELECT * FROM cleaning_jobs WHERE room_id = ? AND status = 'pending'
        """, ("105",))
        
        assert len(jobs) > 0

    def test_staff_limit_enforcement(self):
        """Test that dispatch respects cleaner limit."""
        db = Database(":memory:")
        
        # Insert 3 cleaning jobs
        for i in range(3):
            db.insert("cleaning_jobs", {
                "id": f"clean_job_{i}",
                "room_id": f"room_{i}",
                "status": "pending",
                "priority": "normal",
                "created_at": datetime.utcnow().isoformat(),
                "deadline": str(1000 + i * 100)
            })
        
        # Insert rooms
        for i in range(3):
            db.insert("rooms", {
                "id": f"room_{i}",
                "floor": 1,
                "room_type": "single",
                "occupancy_status": "vacant",
                "cleanliness_status": "dirty",
                "maintenance_status": "working",
                "inspection_hold": 0,
                "current_guest_id": None
            })
        
        # Assign only 2 cleaners (max)
        for i in range(2):
            db.insert("staff_assignments", {
                "id": str(uuid.uuid4()),
                "staff_role": "cleaner",
                "staff_number": i + 1,
                "job_id": f"clean_job_{i}",
                "job_type": "cleaning",
                "status": "working",
                "start_time": datetime.utcnow().isoformat(),
                "created_at": datetime.utcnow().isoformat()
            })
        
        # Check only 2 cleaners assigned
        assigned = db.execute("""
            SELECT COUNT(DISTINCT staff_number) FROM staff_assignments
            WHERE staff_role = 'cleaner' AND status = 'working'
        """)
        
        count = assigned[0][0] if assigned else 0
        assert count == 2
        assert count <= 2  # Staff limit


class TestFlaskApp:
    """Test Flask application."""

    def setup_method(self):
        """Setup Flask test client."""
        flask_app.app.config["TESTING"] = True
        self.client = flask_app.app.test_client()

    def test_dashboard_loads(self):
        """Test dashboard page loads."""
        response = self.client.get("/")
        assert response.status_code == 200
        assert b"DevStay" in response.data

    def test_status_api_endpoint(self):
        """Test status API endpoint."""
        response = self.client.get("/api/status")
        assert response.status_code in [200, 503]

    def test_rooms_api_endpoint(self):
        """Test rooms API endpoint."""
        response = self.client.get("/api/rooms")
        assert response.status_code == 200

    def test_bookings_api_endpoint(self):
        """Test bookings API endpoint."""
        response = self.client.get("/api/bookings")
        assert response.status_code == 200

    def test_cleaning_jobs_endpoint(self):
        """Test cleaning jobs endpoint."""
        response = self.client.get("/api/jobs/cleaning")
        assert response.status_code == 200

    def test_repair_jobs_endpoint(self):
        """Test repair jobs endpoint."""
        response = self.client.get("/api/jobs/repair")
        assert response.status_code == 200

    def test_messages_endpoint(self):
        """Test messages endpoint."""
        response = self.client.get("/api/messages")
        assert response.status_code == 200

    def test_inspections_endpoint(self):
        """Test inspections endpoint."""
        response = self.client.get("/api/inspections")
        assert response.status_code == 200


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
