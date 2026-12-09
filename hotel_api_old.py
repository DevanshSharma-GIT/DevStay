"""Hotel API client with rate limiting and error handling."""
import os
import requests
import time
from typing import Dict, Any, List, Optional
from datetime import datetime
import logging
import urllib3

# Disable SSL warnings for self-signed certificates
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger(__name__)

API_URL = os.environ.get("HOTEL_API_URL", "https://ai-interview.azzurrohotels.com:3007/api/hotel/v1")
API_KEY = os.environ.get("HOTEL_API_KEY", "")

# Rate limiting: 5 requests per second
MIN_REQUEST_INTERVAL = 0.2  # 200ms per request


class RateLimiter:
    """Global rate limiter for API requests."""

    def __init__(self, rate_per_second=5):
        self.rate_per_second = rate_per_second
        self.min_interval = 1.0 / rate_per_second
        self.last_request_time = 0

    def wait(self):
        """Wait until next request is allowed."""
        elapsed = time.time() - self.last_request_time
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self.last_request_time = time.time()


_rate_limiter = RateLimiter(rate_per_second=5)


class HotelAPI:
    """Hotel management API client."""

    def __init__(self):
        self.base_url = API_URL
        self.api_key = API_KEY
        self.session = requests.Session()
        self.session.verify = False  # Disable SSL verification
        self.last_hotel_time = None
        self.simulation_active = True

    def _get_headers(self) -> Dict[str, str]:
        """Get authorization headers."""
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }

    def _handle_response(self, response: requests.Response, endpoint: str) -> Optional[Dict]:
        """Handle API response with proper error handling."""
        try:
            if response.status_code == 200:
                data = response.json()
                if "hotel_time" in data:
                    self.last_hotel_time = data["hotel_time"]
                return data
            elif response.status_code == 409:
                # Simulation not running
                self.simulation_active = False
                logger.warning(f"Simulation paused (409): {response.text}")
                return None
            elif response.status_code == 401 or response.status_code == 403:
                logger.error(f"Authentication failed ({response.status_code}): {response.text}")
                return None
            elif response.status_code == 429:
                logger.warning(f"Rate limited (429): {response.text}")
                return None
            elif 500 <= response.status_code < 600:
                logger.error(f"Server error ({response.status_code}): {response.text}")
                return None
            else:
                logger.error(f"Unexpected status ({response.status_code}): {response.text}")
                return None
        except Exception as e:
            logger.error(f"Error handling response from {endpoint}: {e}")
            return None

    def get_status(self) -> Optional[Dict]:
        """Get hotel status."""
        _rate_limiter.wait()
        try:
            response = self.session.get(
                f"{self.base_url}/status",
                headers=self._get_headers(),
                timeout=10
            )
            return self._handle_response(response, "status")
        except Exception as e:
            logger.error(f"Error getting status: {e}")
            return None

    def get_rooms(self) -> Optional[List[Dict]]:
        """Get all rooms."""
        _rate_limiter.wait()
        try:
            response = self.session.get(
                f"{self.base_url}/rooms",
                headers=self._get_headers(),
                timeout=10
            )
            result = self._handle_response(response, "rooms")
            if result:
                return result.get("rooms", [])
            return None
        except Exception as e:
            logger.error(f"Error getting rooms: {e}")
            return None

    def get_bookings(self) -> Optional[List[Dict]]:
        """Get all bookings."""
        _rate_limiter.wait()
        try:
            response = self.session.get(
                f"{self.base_url}/bookings",
                headers=self._get_headers(),
                timeout=10
            )
            result = self._handle_response(response, "bookings")
            if result:
                return result.get("bookings", [])
            return None
        except Exception as e:
            logger.error(f"Error getting bookings: {e}")
            return None

    def get_events(self, after: int = 0) -> Optional[List[Dict]]:
        """Get events after a specific event ID."""
        _rate_limiter.wait()
        try:
            response = self.session.get(
                f"{self.base_url}/events",
                headers=self._get_headers(),
                params={"after": after},
                timeout=10
            )
            result = self._handle_response(response, "events")
            if result:
                return result.get("events", [])
            return None
        except Exception as e:
            logger.error(f"Error getting events: {e}")
            return None

    def assign_room(self, booking_id: str, room_id: str) -> Optional[Dict]:
        """Assign a room to a booking."""
        _rate_limiter.wait()
        try:
            response = self.session.post(
                f"{self.base_url}/assign",
                json={"booking_id": booking_id, "room_id": room_id},
                headers=self._get_headers(),
                timeout=10
            )
            return self._handle_response(response, "assign")
        except Exception as e:
            logger.error(f"Error assigning room: {e}")
            return None

    def mark_room_clean(self, room_id: str) -> Optional[Dict]:
        """Mark a room as clean."""
        _rate_limiter.wait()
        try:
            response = self.session.post(
                f"{self.base_url}/clean",
                json={"room_id": room_id},
                headers=self._get_headers(),
                timeout=10
            )
            return self._handle_response(response, "clean")
        except Exception as e:
            logger.error(f"Error marking room clean: {e}")
            return None

    def mark_room_repaired(self, room_id: str) -> Optional[Dict]:
        """Mark a room as repaired."""
        _rate_limiter.wait()
        try:
            response = self.session.post(
                f"{self.base_url}/repair",
                json={"room_id": room_id},
                headers=self._get_headers(),
                timeout=10
            )
            return self._handle_response(response, "repair")
        except Exception as e:
            logger.error(f"Error marking room repaired: {e}")
            return None

    def send_reply(self, message_id: str, reply_text: str, escalate: bool = False) -> Optional[Dict]:
        """Send a reply to a guest message."""
        _rate_limiter.wait()
        try:
            response = self.session.post(
                f"{self.base_url}/reply",
                json={
                    "message_id": message_id,
                    "reply_text": reply_text,
                    "escalate": escalate
                },
                headers=self._get_headers(),
                timeout=10
            )
            return self._handle_response(response, "reply")
        except Exception as e:
            logger.error(f"Error sending reply: {e}")
            return None


# Global API instance
api = HotelAPI()
