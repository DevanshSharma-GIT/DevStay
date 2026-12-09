#!/usr/bin/env python3
"""
Monitor 1-hour test run - tracks all API calls, automation actions, and system status.
Provides real-time visibility into what's happening with the automation.
"""

import requests
import json
import time
from datetime import datetime, timedelta
from collections import defaultdict

BASE_URL = "http://localhost:5000"
DURATION_MINUTES = 60
POLL_INTERVAL = 5  # Check every 5 seconds

def print_status(msg, status="INFO"):
    """Print timestamped status message."""
    ts = datetime.now().strftime("%H:%M:%S")
    icon = {
        "INFO": "ℹ️",
        "SUCCESS": "✅",
        "ERROR": "❌",
        "WARNING": "⚠️",
        "ACTIVITY": "📊",
    }.get(status, "•")
    print(f"[{ts}] {icon} {msg}")

def get_connection_status():
    """Get current API connection status."""
    try:
        r = requests.get(f"{BASE_URL}/api/connection-status", timeout=5)
        return r.json()
    except Exception as e:
        return {"error": str(e)}

def get_activities(limit=20):
    """Get recent activity log entries."""
    try:
        r = requests.get(f"{BASE_URL}/api/activity?limit={limit}", timeout=5)
        data = r.json()
        # API returns {"activities": [...]}
        return data.get("activities", []) if isinstance(data, dict) else data
    except Exception as e:
        return []

def get_dashboard_state():
    """Get current dashboard state (rooms, bookings, staff, etc)."""
    try:
        r = requests.get(f"{BASE_URL}/api/status", timeout=5)
        return r.json()
    except Exception as e:
        return {"error": str(e)}

def analyze_activities(activities):
    """Analyze activity log to show summary stats."""
    if not activities:
        return None
    
    # Handle both list and dict formats
    if isinstance(activities, dict):
        activities = activities.get("activities", [])
    
    if not activities:
        return None
    
    stats = defaultdict(int)
    by_type = defaultdict(int)
    errors = []
    
    for act in activities:
        by_type[act.get("type", "UNKNOWN")] += 1
        status = act.get("status", "unknown")
        stats[status] += 1
        
        if status == "error":
            errors.append({
                "action": act.get("action"),
                "details": act.get("details"),
                "timestamp": act.get("timestamp")
            })
    
    return {
        "stats": dict(stats),
        "by_type": dict(by_type),
        "recent_errors": errors[:5]
    }

def print_report(start_time, conn_status, activities, analysis):
    """Print test status report."""
    elapsed = datetime.now() - start_time
    minutes = elapsed.total_seconds() / 60
    
    print("\n" + "="*70)
    print(f"TEST REPORT - {minutes:.1f} minutes elapsed")
    print("="*70)
    
    # Connection status
    if "error" in conn_status:
        print_status("Connection Status: ERROR - " + conn_status["error"], "ERROR")
    else:
        connected = conn_status.get("connected", False)
        sim_active = conn_status.get("simulation_active", False)
        hotel_time = conn_status.get("hotel_time", "N/A")
        
        conn_text = "🟢 CONNECTED" if connected else "🔴 DISCONNECTED"
        sim_text = "▶️ RUNNING" if sim_active else "⏸️ PAUSED"
        
        print(f"  Connection: {conn_text}")
        print(f"  Simulation: {sim_text}")
        print(f"  Hotel Time: {hotel_time}")
        print(f"  Attempts: {conn_status.get('connection_attempts', 0)}")
        
        if conn_status.get("last_error"):
            print(f"  Last Error: {conn_status['last_error']}")
        if conn_status.get("last_successful"):
            print(f"  Last Success: {conn_status['last_successful']}")
    
    # Activity analysis
    if analysis:
        print(f"\n📊 Activity Summary:")
        for status, count in sorted(analysis["stats"].items(), key=lambda x: -x[1]):
            print(f"  {status.upper()}: {count}")
        
        print(f"\n📈 By Type:")
        for type_name, count in sorted(analysis["by_type"].items(), key=lambda x: -x[1]):
            print(f"  {type_name}: {count}")
        
        if analysis["recent_errors"]:
            print(f"\n⚠️ Recent Errors ({len(analysis['recent_errors'])}):")
            for err in analysis["recent_errors"][:3]:
                print(f"  • {err['action']}: {str(err.get('details', {}))[:50]}")
    else:
        print(f"\n📊 No activities yet")
    
    print("="*70 + "\n")

def main():
    """Main monitoring loop."""
    print_status("Starting 1-hour test run monitor", "INFO")
    print_status(f"Duration: {DURATION_MINUTES} minutes", "INFO")
    print_status(f"Poll interval: {POLL_INTERVAL} seconds", "INFO")
    
    start_time = datetime.now()
    end_time = start_time + timedelta(minutes=DURATION_MINUTES)
    last_activity_count = 0
    
    try:
        while datetime.now() < end_time:
            remaining = (end_time - datetime.now()).total_seconds() / 60
            
            # Get current state
            conn = get_connection_status()
            acts = get_activities(limit=50)
            analysis = analyze_activities(acts)
            
            # Show connection status
            if "error" not in conn:
                connected = "🟢" if conn.get("connected") else "🔴"
                sim_active = "▶️" if conn.get("simulation_active") else "⏸️"
                print_status(
                    f"{connected} API | {sim_active} SIM | {remaining:.1f}m left",
                    "INFO"
                )
            
            # Show activity updates
            if acts:
                current_count = len(acts)
                if current_count > last_activity_count:
                    new_activities = current_count - last_activity_count
                    latest = acts[0]  # Most recent
                    print_status(
                        f"Activity: {new_activities} new | "
                        f"{latest.get('action', 'unknown')} "
                        f"({latest.get('status', 'unknown')})",
                        "ACTIVITY"
                    )
                    last_activity_count = current_count
            
            # Print full report every 5 minutes
            if int((datetime.now() - start_time).total_seconds()) % 300 == 0:
                print_report(start_time, conn, acts, analysis)
            
            time.sleep(POLL_INTERVAL)
        
        # Final report
        print_status("Test duration complete - generating final report", "INFO")
        time.sleep(2)
        
        final_conn = get_connection_status()
        final_acts = get_activities(limit=100)
        final_analysis = analyze_activities(final_acts)
        
        print_report(start_time, final_conn, final_acts, final_analysis)
        
        print_status("Test run completed successfully", "SUCCESS")
        print_status("Review dashboard at http://localhost:5000", "INFO")
        print_status("Ready to cancel and restart when you're ready", "WARNING")
        
    except KeyboardInterrupt:
        print_status("Test interrupted by user", "WARNING")
        print_status("Review dashboard at http://localhost:5000", "INFO")
    except Exception as e:
        print_status(f"Monitor error: {e}", "ERROR")

if __name__ == "__main__":
    main()
