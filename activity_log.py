"""Activity log for real-time event tracking."""
import logging
from datetime import datetime
from typing import Dict, List, Optional
from database import db
import json

logger = logging.getLogger(__name__)

class ActivityLog:
    """Track all API calls and automation actions with timestamps."""
    
    MAX_LOG_SIZE = 1000
    
    def __init__(self):
        self.activities = []
        self.load_from_db()
    
    def load_from_db(self):
        """Load recent activities from database."""
        try:
            rows = db.execute("""
                SELECT * FROM activity_log 
                ORDER BY timestamp DESC 
                LIMIT ?
            """, (self.MAX_LOG_SIZE,))
            
            self.activities = []
            for row in rows:
                self.activities.append({
                    "timestamp": row[1],
                    "type": row[2],
                    "action": row[3],
                    "details": json.loads(row[4] or "{}"),
                    "status": row[5]
                })
            self.activities.reverse()
        except Exception as e:
            logger.error(f"Error loading activity log: {e}")
            self.activities = []
    
    def log(self, activity_type: str, action: str, details: Dict = None, status: str = "success"):
        """Log an activity immediately."""
        timestamp = datetime.utcnow().isoformat()
        
        entry = {
            "timestamp": timestamp,
            "type": activity_type,
            "action": action,
            "details": details or {},
            "status": status
        }
        
        self.activities.append(entry)
        
        # Keep only recent activities in memory
        if len(self.activities) > self.MAX_LOG_SIZE:
            self.activities = self.activities[-self.MAX_LOG_SIZE:]
        
        # Save to database
        try:
            db.insert("activity_log", {
                "id": f"{timestamp}_{activity_type}_{action}",
                "timestamp": timestamp,
                "type": activity_type,
                "action": action,
                "details": json.dumps(details or {}),
                "status": status
            })
        except Exception as e:
            logger.error(f"Error saving activity log: {e}")
        
        logger.info(f"[{activity_type.upper()}] {action} - {status}")
    
    def get_recent(self, limit: int = 100) -> List[Dict]:
        """Get recent activities."""
        return self.activities[-limit:] if self.activities else []
    
    def get_by_type(self, activity_type: str, limit: int = 50) -> List[Dict]:
        """Get activities by type."""
        return [a for a in self.activities if a["type"] == activity_type][-limit:]
    
    def clear(self):
        """Clear all activities."""
        self.activities = []
        try:
            db.execute("DELETE FROM activity_log")
        except Exception as e:
            logger.error(f"Error clearing activity log: {e}")

# Global activity log
activity_log = ActivityLog()
