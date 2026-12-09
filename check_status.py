#!/usr/bin/env python3
"""
Quick status check - shows current system state during 1-hour test run.
Run this anytime to see what's happening.
"""

import requests
import sys
from datetime import datetime
from collections import defaultdict

BASE_URL = "http://localhost:5000"
COLORS = {
    "GREEN": "\033[92m",
    "RED": "\033[91m",
    "YELLOW": "\033[93m",
    "BLUE": "\033[94m",
    "RESET": "\033[0m",
    "BOLD": "\033[1m",
}

def colored(text, color):
    """Return colored text."""
    return f"{COLORS[color]}{text}{COLORS['RESET']}"

def print_header(text):
    """Print section header."""
    print(f"\n{colored(text, 'BOLD')}")
    print("─" * 70)

def check_flask():
    """Check if Flask server is running."""
    try:
        r = requests.get(f"{BASE_URL}/api/connection-status", timeout=3)
        return r.status_code == 200
    except:
        return False

def get_connection_status():
    """Get current connection status."""
    try:
        r = requests.get(f"{BASE_URL}/api/connection-status", timeout=5)
        return r.json()
    except Exception as e:
        return {"error": str(e)}

def get_activities(limit=50):
    """Get recent activities."""
    try:
        r = requests.get(f"{BASE_URL}/api/activity?limit={limit}", timeout=5)
        data = r.json()
        return data.get("activities", [])
    except:
        return []

def show_connection_info():
    """Show connection status."""
    print_header("🔌 CONNECTION STATUS")
    
    conn = get_connection_status()
    
    if "error" in conn:
        print(f"{colored('❌ ERROR:', 'RED')} Cannot reach server")
        print(f"   {conn['error']}")
        return
    
    # Connected?
    is_connected = conn.get("connected", False)
    status_icon = colored("🟢", "GREEN") if is_connected else colored("🔴", "RED")
    print(f"{status_icon} Connected: {is_connected}")
    
    # Simulation?
    is_active = conn.get("simulation_active", False)
    sim_icon = colored("▶️", "GREEN") if is_active else colored("⏸️", "YELLOW")
    print(f"{sim_icon} Simulation: {'RUNNING' if is_active else 'PAUSED'}")
    
    # Hotel time
    hotel_time = conn.get("hotel_time", "N/A")
    print(f"⏱️  Hotel Time: {hotel_time}")
    
    # Attempts
    attempts = conn.get("connection_attempts", 0)
    if attempts > 0:
        print(f"🔄 Reconnection Attempts: {attempts}")
    
    # Last error
    if conn.get("last_error"):
        print(f"{colored('⚠️  Last Error:', 'YELLOW')} {conn['last_error']}")
    
    # Last success
    if conn.get("last_successful"):
        print(f"✅ Last Success: {conn['last_successful']}")

def show_activities():
    """Show recent activities."""
    print_header("📊 ACTIVITY LOG")
    
    activities = get_activities(limit=15)
    
    if not activities:
        print(colored("No activities yet", "YELLOW"))
        return
    
    print(f"Total activities: {len(activities)}\n")
    
    # Group by status
    by_status = defaultdict(list)
    for act in activities:
        by_status[act.get("status", "unknown")].append(act)
    
    # Show summary
    print("Summary by status:")
    for status, acts in sorted(by_status.items(), key=lambda x: -len(x[1])):
        count = len(acts)
        icon = {
            "success": colored("✅", "GREEN"),
            "error": colored("❌", "RED"),
            "paused": colored("⏸️", "YELLOW"),
            "pending": colored("⏳", "BLUE"),
            "connection_error": colored("🔌", "RED"),
            "timeout": colored("⏱️", "YELLOW"),
        }.get(status, "•")
        print(f"  {icon} {status.upper()}: {count}")
    
    # Show recent entries
    print("\nRecent 10 activities:")
    for i, act in enumerate(activities[:10]):
        ts = act.get("timestamp", "")[:19]
        action = act.get("action", "unknown")
        status = act.get("status", "unknown")
        
        # Color code the status
        if status == "success":
            status_col = colored(status, "GREEN")
        elif status == "error":
            status_col = colored(status, "RED")
        elif status == "paused":
            status_col = colored(status, "YELLOW")
        else:
            status_col = status
        
        # Truncate if needed
        if len(action) > 40:
            action = action[:37] + "..."
        
        print(f"  {i+1}. [{ts}] {action:<40} {status_col}")

def show_summary():
    """Show test summary."""
    print_header("📈 TEST SUMMARY")
    
    activities = get_activities(limit=1000)
    
    if not activities:
        print(colored("No activities to analyze", "YELLOW"))
        return
    
    # Count by type
    by_type = defaultdict(int)
    by_status = defaultdict(int)
    
    for act in activities:
        by_type[act.get("type", "unknown")] += 1
        by_status[act.get("status", "unknown")] += 1
    
    print(f"Total activities analyzed: {len(activities)}\n")
    
    print("By type:")
    for type_name, count in sorted(by_type.items(), key=lambda x: -x[1]):
        print(f"  • {type_name}: {count}")
    
    print("\nBy status:")
    for status, count in sorted(by_status.items(), key=lambda x: -x[1]):
        icon = {
            "success": "✅",
            "error": "❌",
            "paused": "⏸️",
        }.get(status, "•")
        print(f"  {icon} {status}: {count}")
    
    # Success rate
    total = len(activities)
    success = by_status.get("success", 0)
    errors = by_status.get("error", 0)
    paused = by_status.get("paused", 0)
    
    if total > 0:
        success_rate = (success / (total - paused)) * 100 if (total - paused) > 0 else 0
        print(f"\n📊 Success Rate: {colored(f'{success_rate:.1f}%', 'GREEN')}")
        print(f"   ✅ {success} successful")
        print(f"   ❌ {errors} errors")
        print(f"   ⏸️  {paused} paused")

def main():
    """Main function."""
    # Check if Flask is running
    print(colored("\n🔍 DevStay Status Check", "BOLD"))
    print("─" * 70)
    
    if not check_flask():
        print(colored("\n❌ Flask server is NOT running!", "RED"))
        print("   Start it with: python3 app.py")
        sys.exit(1)
    
    print(colored("✅ Flask server is running", "GREEN"))
    
    # Show details
    show_connection_info()
    show_activities()
    show_summary()
    
    # Footer
    print("\n" + "─" * 70)
    print(f"Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"Dashboard: {colored('http://localhost:5000', 'BLUE')}")
    print(f"Activity Log Tab: Real-time updates\n")

if __name__ == "__main__":
    main()
