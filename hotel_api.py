"""Hotel API client with rate limiting, auto-reconnect and activity logging."""
import os
import requests
import time
from typing import Dict, Any, List, Optional
from datetime import datetime
import logging
import urllib3
import json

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
    """Hotel management API client with auto-reconnect."""

    def __init__(self):
        self.base_url = API_URL
        self.api_key = API_KEY
        self.session = requests.Session()
        self.session.verify = False  # Disable SSL verification
        self.last_hotel_time = None
        self.simulation_active = True
        self.connection_attempts = 0
        self.last_connection_error = None
        self.last_error_message = None
        self.last_error_status = None
        self.last_successful_call = None
        self.reconnect_delay = 1  # Start with 1 second
        self.max_reconnect_delay = 10
        self.activity_log = None
        self._init_activity_log()

    def _init_activity_log(self):
        """Initialize activity log (lazy load to avoid circular import)."""
        try:
            if self.activity_log is None:
                from activity_log import activity_log
                self.activity_log = activity_log
        except Exception as e:
            logger.debug(f"Activity log not available yet: {e}")

    def _get_headers(self) -> Dict[str, str]:
        """Get authorization headers."""
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }

    def _log_activity(self, endpoint: str, method: str = "GET", status: str = "success", details: Dict = None, error: str = None):
        """Log API activity."""
        try:
            if self.activity_log:
                detail_dict = details or {}
                if error:
                    detail_dict["error"] = error
                self.activity_log.log(
                    "API_CALL",
                    f"{method} /{endpoint}",
                    details=detail_dict,
                    status=status
                )
        except Exception as e:
            logger.debug(f"Could not log activity: {e}")

    def _handle_response(self, response: requests.Response, endpoint: str, method: str = "GET") -> Optional[Dict]:
        """Handle API response with proper error handling and auto-reconnect."""
        try:
            if 200 <= response.status_code < 300:
                if response.status_code == 204 or not response.content:
                    data = {}
                else:
                    data = response.json()
                if "hotel_time" in data:
                    self.last_hotel_time = data["hotel_time"]
                    # AUTO-DETECT: Simulation is running if we get valid hotel_time
                    if not self.simulation_active:
                        logger.info(f"🚀 SIMULATION RESUMED! Hotel time: {data['hotel_time']}")
                        self.simulation_active = True
                    if data.get("finished") is True:
                        self.simulation_active = False
                
                self.last_successful_call = datetime.utcnow()
                self.connection_attempts = 0
                self.reconnect_delay = 1
                self.last_connection_error = None
                self.last_error_message = None
                self.last_error_status = None
                self._log_activity(endpoint, method, "success", {"response_size": len(str(data))})
                return data
            elif response.status_code in (409, 410):
                # Simulation not running - but check if it was previously running
                # This allows auto-detection of simulation restart
                was_active = self.simulation_active
                self.simulation_active = False
                error = "No hotel day running" if response.status_code == 409 else "Hotel day is over"
                self.last_error_status = response.status_code
                self.last_error_message = response.text
                self._log_activity(endpoint, method, "paused", error=error)
                if was_active:
                    logger.warning(f"Simulation paused ({response.status_code}): {response.text}")
                return None
            elif response.status_code == 401 or response.status_code == 403:
                self.last_error_status = response.status_code
                self.last_error_message = response.text
                self._log_activity(endpoint, method, "auth_failed", error="Authentication failed")
                logger.error(f"Authentication failed ({response.status_code}): {response.text}")
                return None
            elif response.status_code == 429:
                self.last_error_status = response.status_code
                self.last_error_message = response.text
                self._log_activity(endpoint, method, "rate_limited", error="Too many requests")
                logger.warning(f"Rate limited (429): {response.text}")
                return None
            elif 500 <= response.status_code < 600:
                self.last_error_status = response.status_code
                self.last_error_message = response.text
                self._log_activity(endpoint, method, "server_error", error=f"Server error {response.status_code}")
                logger.error(f"Server error ({response.status_code}): {response.text}")
                return None
            else:
                self.last_error_status = response.status_code
                self.last_error_message = response.text
                self._log_activity(endpoint, method, "error", error=f"Status {response.status_code}")
                logger.error(f"Unexpected status ({response.status_code}): {response.text}")
                return None
        except Exception as e:
            self._log_activity(endpoint, method, "error", error=str(e))
            logger.error(f"Error handling response from {endpoint}: {e}")
            return None

    def _make_request(self, method: str, endpoint: str, json_data: Optional[Dict] = None, retries: int = 3) -> Optional[Dict]:
        """Make HTTP request with auto-reconnect."""
        for attempt in range(retries):
            try:
                _rate_limiter.wait()
                url = f"{self.base_url}/{endpoint}"
                
                if method == "GET":
                    response = self.session.get(url, headers=self._get_headers(), timeout=10)
                elif method == "POST":
                    response = self.session.post(url, json=json_data, headers=self._get_headers(), timeout=10)
                else:
                    raise ValueError(f"Unsupported method: {method}")
                
                result = self._handle_response(response, endpoint, method)
                if result is not None:
                    return result
                retryable = (
                    self.last_error_status == 429
                    or (
                        self.last_error_status is not None
                        and 500 <= self.last_error_status < 600
                    )
                )
                if not retryable or attempt >= retries - 1:
                    return None
                wait_time = min(0.5 * (2 ** attempt), self.max_reconnect_delay)
                logger.warning(
                    "Retrying %s after HTTP %s in %.1fs (attempt %s/%s)",
                    endpoint,
                    self.last_error_status,
                    wait_time,
                    attempt + 1,
                    retries,
                )
                time.sleep(wait_time)
            except requests.ConnectionError as e:
                self.last_connection_error = str(e)
                self.connection_attempts += 1
                self._log_activity(endpoint, method, "connection_error", error=str(e))
                
                if attempt < retries - 1:
                    wait_time = min(self.reconnect_delay, self.max_reconnect_delay)
                    logger.warning(f"Connection error on {endpoint} (attempt {attempt + 1}/{retries}), retrying in {wait_time}s: {e}")
                    time.sleep(wait_time)
                    self.reconnect_delay = min(self.reconnect_delay * 2, self.max_reconnect_delay)
                else:
                    logger.error(f"Failed to connect after {retries} attempts: {e}")
                    self._log_activity(endpoint, method, "failed", error=f"Failed after {retries} retries")
                    return None
            except requests.Timeout as e:
                self.last_connection_error = f"Timeout: {str(e)}"
                self._log_activity(endpoint, method, "timeout", error=str(e))
                if attempt < retries - 1:
                    logger.warning(f"Timeout on {endpoint}, retrying...")
                    time.sleep(1)
                else:
                    logger.error(f"Timeout on {endpoint} after {retries} attempts")
                    return None
            except Exception as e:
                self._log_activity(endpoint, method, "error", error=str(e))
                logger.error(f"Error on {endpoint}: {e}")
                return None
        
        return None

    def get_status(self) -> Optional[Dict]:
        """Get hotel status."""
        return self._make_request("GET", "status")

    def get_rooms(self) -> Optional[List[Dict]]:
        """Get list of rooms."""
        result = self._make_request("GET", "rooms")
        return result.get("rooms", []) if result and isinstance(result, dict) else result

    def get_bookings(self) -> Optional[List[Dict]]:
        """Get every page of one consistent booking report."""
        result = self._make_request("GET", "bookings")
        if result is None:
            return None
        if isinstance(result, list):
            return result
        if not isinstance(result, dict) or not isinstance(result.get("bookings"), list):
            logger.error("Invalid booking report response")
            return None

        pages = result.get("pages", 1)
        if not isinstance(pages, int) or isinstance(pages, bool) or pages < 1:
            logger.error("Invalid booking report page count: %r", pages)
            return None
        if result.get("page", 1) != 1:
            logger.error("Booking report did not begin at page 1")
            return None

        bookings = list(result["bookings"])
        report_time = result.get("report_time")
        for page_number in range(2, pages + 1):
            page = self._make_request("GET", f"bookings?page={page_number}")
            if page is None:
                logger.error("Failed to fetch booking report page %s", page_number)
                return None
            if (
                not isinstance(page, dict)
                or page.get("page") != page_number
                or page.get("pages") != pages
                or page.get("report_time") != report_time
                or not isinstance(page.get("bookings"), list)
            ):
                logger.error("Inconsistent booking report page %s", page_number)
                return None
            bookings.extend(page["bookings"])
        return bookings

    def get_events(self, after: int = 0) -> Optional[List[Dict]]:
        """Get events after a specific ID."""
        result = self._make_request("GET", f"events?after={after}")
        return result.get("events", []) if result and isinstance(result, dict) else result

    def get_events_page(self, after: int = 0) -> Optional[Dict[str, Any]]:
        """Get one event page, retaining the server's pagination cursor."""
        result = self._make_request("GET", f"events?after={after}")
        return result if isinstance(result, dict) else None

    def assign_room(self, booking_id: str, room_id: str) -> Optional[Dict]:
        """Assign a room to a booking."""
        self._log_activity("assign", "POST", details={"booking": booking_id, "room": room_id})
        return self._make_request(
            "POST",
            "assign",
            {"booking_id": booking_id, "room": int(room_id)},
        )

    def mark_room_clean(self, room_id: str) -> Optional[Dict]:
        """Mark a room as clean (dispatch cleaning)."""
        # API expects "room" not "room_id"
        self._log_activity("clean", "POST", details={"room": room_id})
        return self._make_request("POST", "clean", {"room": int(room_id)})

    def mark_room_repaired(self, room_id: str) -> Optional[Dict]:
        """Mark a room as repaired (dispatch repair)."""
        # API expects "room" not "room_id"
        self._log_activity("repair", "POST", details={"room": room_id})
        return self._make_request("POST", "repair", {"room": int(room_id)})

    def send_reply(self, message_id: str, reply_text: str, escalate: bool = False, topics: list = None) -> Optional[Dict]:
        """Send a reply to a guest message."""
        if topics is None:
            topics = []
            # Auto-detect topics from reply text
            text_lower = reply_text.lower()
            if any(w in text_lower for w in ["repair", "broken", "fix", "issue", "maintenance"]):
                topics.append("room_problem")
            if any(w in text_lower for w in ["safety", "emergency", "hurt", "injury"]):
                topics.append("safety")
            if any(w in text_lower for w in ["refund", "money", "compensation", "reimburse"]):
                topics.append("refund")
            if any(w in text_lower for w in ["arrive", "arrival", "check-in"]):
                topics.append("late_arrival")
            if any(w in text_lower for w in ["lost", "missing", "property"]):
                topics.append("lost_property")
            if not topics:
                topics.append("question")

        self._log_activity("reply", "POST", details={"message_id": message_id, "escalate": escalate, "length": len(reply_text)})
        return self._make_request("POST", "reply", {
            "message_id": message_id,
            "text": reply_text,
            "escalate": escalate,
            "topics": topics
        })
    def get_connection_status(self) -> Dict[str, Any]:
        """Get current connection status."""
        return {
            "connected": self.last_connection_error is None,
            "last_error": self.last_connection_error,
            "last_successful": self.last_successful_call.isoformat() if self.last_successful_call else None,
            "simulation_active": self.simulation_active,
            "hotel_time": self.last_hotel_time,
            "connection_attempts": self.connection_attempts
            ,"last_error_status": self.last_error_status,
            "last_error_message": self.last_error_message,
        }

# Global API instance
api = HotelAPI()
