"""Database initialization and models."""
import sqlite3
import os
from datetime import datetime
from contextlib import contextmanager
import threading

DB_FILE = os.environ.get("DATABASE", "devstay.db")
_db_lock = threading.RLock()


class Database:
    """Thread-safe SQLite database wrapper."""

    def __init__(self, db_path=DB_FILE):
        self.db_path = db_path
        self._thread_local = threading.local()
        self.init_db()

    @contextmanager
    def get_connection(self):
        """Get thread-local database connection."""
        if not hasattr(self._thread_local, "connection") or self._thread_local.connection is None:
            self._thread_local.connection = sqlite3.connect(self.db_path, check_same_thread=False)
            self._thread_local.connection.row_factory = sqlite3.Row
        conn = self._thread_local.connection
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        else:
            conn.commit()

    def init_db(self):
        """Initialize database schema."""
        with self.get_connection() as conn:
            cursor = conn.cursor()

            # Bookings table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS bookings (
                    id TEXT PRIMARY KEY,
                    guest_id TEXT,
                    guest_name TEXT,
                    room_type TEXT,
                    children INTEGER DEFAULT 0,
                    nights INTEGER DEFAULT 1,
                    accessibility_required BOOLEAN DEFAULT 0,
                    check_in_time INTEGER,
                    check_out_time INTEGER,
                    status TEXT,
                    assigned_room TEXT,
                    special_requests TEXT,
                    arrival_time TEXT,
                    checkout_due TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Rooms table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS rooms (
                    id TEXT PRIMARY KEY,
                    floor INTEGER,
                    room_type TEXT,
                    occupancy_status TEXT,
                    cleanliness_status TEXT,
                    maintenance_status TEXT,
                    last_updated TEXT,
                    inspection_hold BOOLEAN DEFAULT 0,
                    current_guest_id TEXT
                )
            """)

            # Cleaning jobs
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS cleaning_jobs (
                    id TEXT PRIMARY KEY,
                    room_id TEXT,
                    status TEXT,
                    priority TEXT DEFAULT 'normal',
                    created_at TEXT,
                    deadline TEXT,
                    assigned_to TEXT,
                    started_at TEXT,
                    completed_at TEXT,
                    FOREIGN KEY(room_id) REFERENCES rooms(id)
                )
            """)

            # Repair jobs
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS repair_jobs (
                    id TEXT PRIMARY KEY,
                    room_id TEXT,
                    status TEXT,
                    priority TEXT DEFAULT 'normal',
                    description TEXT,
                    created_at TEXT,
                    deadline TEXT,
                    assigned_to TEXT,
                    started_at TEXT,
                    completed_at TEXT,
                    FOREIGN KEY(room_id) REFERENCES rooms(id)
                )
            """)

            # Guest messages
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS guest_messages (
                    id TEXT PRIMARY KEY,
                    message_id TEXT,
                    booking_id TEXT,
                    guest_id TEXT,
                    text TEXT,
                    message_type TEXT,
                    content TEXT,
                    escalate BOOLEAN DEFAULT 0,
                    deadline TEXT,
                    status TEXT,
                    received_at TEXT,
                    created_at TEXT,
                    replied_at TEXT,
                    FOREIGN KEY(booking_id) REFERENCES bookings(id)
                )
            """)

            # Inspection holds
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS inspection_holds (
                    id TEXT PRIMARY KEY,
                    room_id TEXT,
                    deadline TEXT,
                    guest_rooms TEXT,
                    status TEXT,
                    created_at TEXT,
                    completed_at TEXT,
                    FOREIGN KEY(room_id) REFERENCES rooms(id)
                )
            """)

            # API events cursor
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS api_events_cursor (
                    id INTEGER PRIMARY KEY,
                    last_event_id INTEGER DEFAULT 0
                )
            """)

            # Initialize cursor
            cursor.execute("SELECT COUNT(*) FROM api_events_cursor")
            if cursor.fetchone()[0] == 0:
                cursor.execute("INSERT INTO api_events_cursor (last_event_id) VALUES (0)")

            # Action history (for deduplication)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS action_history (
                    id TEXT PRIMARY KEY,
                    action_type TEXT,
                    target_id TEXT,
                    status TEXT,
                    created_at TEXT,
                    api_response TEXT
                )
            """)

            # Staff assignments
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS staff_assignments (
                    id TEXT PRIMARY KEY,
                    staff_role TEXT,
                    staff_number INTEGER,
                    job_id TEXT,
                    job_type TEXT,
                    status TEXT,
                    start_time TEXT,
                    end_time TEXT,
                    created_at TEXT
                )
            """)

            # Activity log
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS activity_log (
                    id TEXT PRIMARY KEY,
                    timestamp TEXT,
                    type TEXT,
                    action TEXT,
                    details TEXT,
                    status TEXT
                )
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS run_state (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS pending_arrivals (
                    booking_id TEXT PRIMARY KEY,
                    received_at TEXT,
                    last_attempt TEXT
                )
            """)

            conn.commit()
            self._migrate_columns(cursor)

    @staticmethod
    def _migrate_columns(cursor):
        """Add columns introduced after the first database version."""
        migrations = {
            "bookings": {
                "children": "INTEGER DEFAULT 0",
                "nights": "INTEGER DEFAULT 1",
                "check_in_time": "INTEGER",
                "check_out_time": "INTEGER",
                "arrival_time": "TEXT",
                "checkout_due": "TEXT",
            },
            "guest_messages": {
                "message_id": "TEXT",
                "text": "TEXT",
                "message_type": "TEXT",
                "content": "TEXT",
                "received_at": "TEXT",
                "created_at": "TEXT",
                "reply_text": "TEXT",
                "reply_topics": "TEXT",
                "api_result": "TEXT",
            },
            "repair_jobs": {
                "requester_name": "TEXT",
                "source_message_id": "TEXT",
            },
        }
        for table, columns in migrations.items():
            existing = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            for name, definition in columns.items():
                if name not in existing:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        cursor.execute("""
            UPDATE repair_jobs
            SET started_at = (
                SELECT start_time FROM staff_assignments
                WHERE staff_assignments.job_id = repair_jobs.id
                  AND staff_assignments.job_type = 'repair'
                ORDER BY start_time ASC
                LIMIT 1
            )
            WHERE started_at IS NULL
              AND EXISTS (
                SELECT 1 FROM staff_assignments
                WHERE staff_assignments.job_id = repair_jobs.id
                  AND staff_assignments.job_type = 'repair'
            )
        """)
        cursor.execute("""
            UPDATE repair_jobs
            SET requester_name = 'Hotel operations'
            WHERE requester_name IS NULL
        """)

    def execute(self, query, params=()):
        """Execute query and return all results."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(query, params)
            return cursor.fetchall()

    def execute_one(self, query, params=()):
        """Execute query and return first result."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(query, params)
            return cursor.fetchone()

    def insert(self, table, data):
        """Insert data into table."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            columns = ", ".join(data.keys())
            placeholders = ", ".join(["?" for _ in data])
            query = f"INSERT INTO {table} ({columns}) VALUES ({placeholders})"
            cursor.execute(query, tuple(data.values()))
            conn.commit()

    def update(self, table, data, where):
        """Update table rows."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            updates = ", ".join([f"{k} = ?" for k in data.keys()])
            if where:
                where_clause = " AND ".join([f"{k} = ?" for k in where.keys()])
                query = f"UPDATE {table} SET {updates} WHERE {where_clause}"
                params = list(data.values()) + list(where.values())
            else:
                # Update all rows if no WHERE clause
                query = f"UPDATE {table} SET {updates}"
                params = list(data.values())
            cursor.execute(query, params)
            conn.commit()

    def delete(self, table, where):
        """Delete from table."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            where_clause = " AND ".join([f"{k} = ?" for k in where.keys()])
            query = f"DELETE FROM {table} WHERE {where_clause}"
            cursor.execute(query, tuple(where.values()))
            conn.commit()


# Global database instance
db = Database()
