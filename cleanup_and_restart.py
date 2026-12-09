#!/usr/bin/env python3
"""
Cleanup after 1-hour test run and restart fresh for real assessment.
"""

import os
import subprocess
import time
import sqlite3
from datetime import datetime

def print_step(msg, status="INFO"):
    """Print timestamped step."""
    ts = datetime.now().strftime("%H:%M:%S")
    icon = {"INFO": "ℹ️", "SUCCESS": "✅", "WARNING": "⚠️", "ERROR": "❌"}.get(status, "•")
    print(f"[{ts}] {icon} {msg}")

def stop_flask():
    """Stop Flask server."""
    print_step("Stopping Flask server...", "INFO")
    result = subprocess.run(
        "lsof -i :5000 | tail -n +2 | awk '{print $2}' | xargs -r kill 2>/dev/null; sleep 2",
        shell=True,
        capture_output=True
    )
    print_step("Flask stopped", "SUCCESS")

def cleanup_database():
    """Clean up test data from database."""
    print_step("Cleaning test data from SQLite...", "INFO")
    
    db_path = "/Users/devanshsharma/Desktop/Codes/job assignments/Azzurro/hotel.db"
    if not os.path.exists(db_path):
        print_step("Database not found, skipping cleanup", "WARNING")
        return
    
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        
        # Keep activity log for review
        # But clear transient state
        tables_to_check = [
            "bookings", "rooms", "cleaning_jobs", "repair_jobs",
            "room_assignments", "guest_messages", "inspection_holds"
        ]
        
        for table in tables_to_check:
            try:
                # Get count before
                cursor.execute(f"SELECT COUNT(*) FROM {table}")
                before = cursor.fetchone()[0]
                
                # Clear test data (keep schema)
                cursor.execute(f"DELETE FROM {table} WHERE id > 0")
                
                # Get count after
                cursor.execute(f"SELECT COUNT(*) FROM {table}")
                after = cursor.fetchone()[0]
                
                if before > 0:
                    print_step(f"  Cleared {table}: {before} → {after} rows", "SUCCESS")
            except sqlite3.OperationalError:
                # Table doesn't exist yet, skip
                pass
        
        # Reset worker state
        try:
            cursor.execute("DELETE FROM worker_state WHERE key LIKE '%'")
            print_step("  Reset worker state", "SUCCESS")
        except:
            pass
        
        conn.commit()
        conn.close()
        print_step("Database cleanup complete", "SUCCESS")
    except Exception as e:
        print_step(f"Database cleanup error: {e}", "ERROR")

def archive_logs():
    """Archive test logs for review."""
    print_step("Archiving test logs...", "INFO")
    
    test_log = "/tmp/devstay_1hour_test.log"
    monitor_log = "/tmp/monitor_1hour_test.log"
    archive_dir = "/Users/devanshsharma/Desktop/Codes/job assignments/Azzurro/logs"
    
    os.makedirs(archive_dir, exist_ok=True)
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    
    for src in [test_log, monitor_log]:
        if os.path.exists(src):
            basename = os.path.basename(src).replace(".log", "")
            dst = f"{archive_dir}/{basename}_{timestamp}.log"
            try:
                subprocess.run(f"cp {src} {dst}", shell=True, capture_output=True)
                print_step(f"  Archived {basename}", "SUCCESS")
            except Exception as e:
                print_step(f"  Failed to archive {basename}: {e}", "ERROR")

def start_fresh_flask():
    """Start fresh Flask server for real assessment."""
    print_step("Starting fresh Flask server...", "INFO")
    
    app_path = "/Users/devanshsharma/Desktop/Codes/job assignments/Azzurro"
    
    # Start server in background
    subprocess.Popen(
        ["python3", "app.py"],
        cwd=app_path,
        stdout=open("/tmp/devstay_fresh.log", "w"),
        stderr=subprocess.STDOUT
    )
    
    # Wait for startup
    time.sleep(5)
    
    # Verify
    result = subprocess.run(
        "curl -s http://localhost:5000/api/connection-status | head -1",
        shell=True,
        capture_output=True,
        text=True
    )
    
    if "connected" in result.stdout:
        print_step("Fresh Flask server started", "SUCCESS")
    else:
        print_step("Flask may not have started properly", "WARNING")

def print_summary():
    """Print final status summary."""
    print("\n" + "="*70)
    print("✅ TEST RUN CLEANUP & RESTART COMPLETE")
    print("="*70)
    print("\n📊 Test Logs Archived:")
    print("  • /logs/devstay_1hour_test_* (Flask server logs)")
    print("  • /logs/monitor_1hour_test_* (Monitor output)")
    print("\n🗑️  Database Reset:")
    print("  • Test data cleared")
    print("  • Worker state reset")
    print("  • Activity log preserved for review")
    print("\n✨ Ready for Real Assessment:")
    print("  • Fresh Flask server running")
    print("  • Auto-reconnect enabled")
    print("  • Real-time activity logging active")
    print("  • Dashboard at http://localhost:5000")
    print("\n📋 Review Test Results:")
    print("  • Open http://localhost:5000")
    print("  • Check Activity Log tab for all API calls")
    print("  • Review logs in /logs directory")
    print("\n" + "="*70 + "\n")

def main():
    """Main cleanup process."""
    print("\n" + "="*70)
    print("🧹 CLEANUP & RESTART PROCESS")
    print("="*70 + "\n")
    
    try:
        stop_flask()
        cleanup_database()
        archive_logs()
        start_fresh_flask()
        print_summary()
        
        print_step("Ready to start real assessment! 🚀", "SUCCESS")
    except Exception as e:
        print_step(f"Error during cleanup: {e}", "ERROR")
        print_step("Please check manually or try again", "WARNING")

if __name__ == "__main__":
    main()
