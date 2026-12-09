#!/usr/bin/env python3
"""Monitor DevStay automation in real-time"""
import sqlite3
import json
import time
from datetime import datetime

def get_db():
    conn = sqlite3.connect('devstay.db')
    conn.row_factory = sqlite3.Row
    return conn

def print_status():
    try:
        conn = get_db()
        c = conn.cursor()
        
        print("\n" + "="*70)
        print(f"DEVSTAY MONITORING - {datetime.now().strftime('%H:%M:%S')}")
        print("="*70)
        
        # API Events
        c.execute("SELECT COUNT(*) as count FROM api_events_cursor")
        last_event = c.fetchone()
        print(f"\n📡 API Events Processed: {last_event['count']}")
        
        # Rooms
        c.execute("SELECT status, COUNT(*) as count FROM rooms GROUP BY status")
        for row in c.fetchall():
            status_map = {'free': '🟢', 'occupied': '🔵', 'dirty': '🟡', 'broken': '🔴'}
            icon = status_map.get(row['status'], '⚪')
            print(f"   {icon} {row['status'].upper()}: {row['count']}")
        
        # Bookings
        c.execute("SELECT COUNT(*) as count FROM bookings WHERE status='pending'")
        pending = c.fetchone()['count']
        c.execute("SELECT COUNT(*) as count FROM bookings WHERE status='assigned'")
        assigned = c.fetchone()['count']
        print(f"\n📋 Bookings:")
        print(f"   📌 Pending: {pending}")
        print(f"   ✅ Assigned: {assigned}")
        
        # Staff
        c.execute("""
            SELECT staff_number, COUNT(*) as job_count 
            FROM staff_assignments 
            WHERE status='working'
            GROUP BY staff_number
        """)
        print(f"\n👥 Staff Dispatch Status:")
        for row in c.fetchall():
            staff_type = "🧹 Cleaner" if row['staff_number'] <= 2 else "🔧 Technician"
            print(f"   {staff_type} #{row['staff_number']}: {row['job_count']} active job(s)")
        
        c.execute("SELECT COUNT(*) as count FROM staff_assignments WHERE status='working'")
        total_working = c.fetchone()['count']
        
        # Cleaning Jobs
        c.execute("SELECT COUNT(*) as count FROM cleaning_jobs WHERE status='pending'")
        cleaning_pending = c.fetchone()['count']
        c.execute("SELECT COUNT(*) as count FROM cleaning_jobs WHERE status='dispatched'")
        cleaning_dispatched = c.fetchone()['count']
        c.execute("SELECT COUNT(*) as count FROM cleaning_jobs WHERE status='completed'")
        cleaning_completed = c.fetchone()['count']
        
        print(f"\n🧹 Cleaning Queue:")
        print(f"   📌 Pending: {cleaning_pending}")
        print(f"   🚀 Dispatched: {cleaning_dispatched}")
        print(f"   ✅ Completed: {cleaning_completed}")
        
        # Repair Jobs
        c.execute("SELECT COUNT(*) as count FROM repair_jobs WHERE status='pending'")
        repair_pending = c.fetchone()['count']
        c.execute("SELECT COUNT(*) as count FROM repair_jobs WHERE status='dispatched'")
        repair_dispatched = c.fetchone()['count']
        c.execute("SELECT COUNT(*) as count FROM repair_jobs WHERE status='completed'")
        repair_completed = c.fetchone()['count']
        
        print(f"\n🔧 Repair Queue:")
        print(f"   📌 Pending: {repair_pending}")
        print(f"   🚀 Dispatched: {repair_dispatched}")
        print(f"   ✅ Completed: {repair_completed}")
        
        # Messages
        c.execute("SELECT COUNT(*) as count FROM guest_messages WHERE status='pending'")
        msg_pending = c.fetchone()['count']
        c.execute("SELECT COUNT(*) as count FROM guest_messages WHERE status='replied'")
        msg_replied = c.fetchone()['count']
        
        print(f"\n💬 Guest Messages:")
        print(f"   📌 Pending Reply: {msg_pending}")
        print(f"   ✅ Replied: {msg_replied}")
        
        # Inspection Holds
        c.execute("SELECT COUNT(*) as count FROM inspection_holds WHERE status='pending'")
        inspect_pending = c.fetchone()['count']
        c.execute("SELECT COUNT(*) as count FROM inspection_holds WHERE status='completed'")
        inspect_completed = c.fetchone()['count']
        
        print(f"\n🔍 Inspections:")
        print(f"   ⏳ Pending: {inspect_pending}")
        print(f"   ✅ Completed: {inspect_completed}")
        
        # Recent Actions
        c.execute("""
            SELECT action_type, COUNT(*) as count 
            FROM action_history 
            WHERE created_at > datetime('now', '-1 minute')
            GROUP BY action_type
        """)
        actions = c.fetchall()
        if actions:
            print(f"\n⚡ Recent Actions (Last 1 min):")
            for row in actions:
                print(f"   • {row['action_type']}: {row['count']}")
        
        # Rate Limiter Status
        c.execute("SELECT COUNT(*) as api_calls FROM action_history WHERE created_at > datetime('now', '-1 second')")
        api_calls = c.fetchone()['api_calls']
        print(f"\n🚦 API Rate: {api_calls} calls/second")
        
        conn.close()
        
    except Exception as e:
        print(f"❌ Error: {e}")

if __name__ == '__main__':
    print("Starting DevStay Monitor... (Ctrl+C to stop)")
    print("Updates every 2 seconds")
    
    try:
        while True:
            print_status()
            time.sleep(2)
    except KeyboardInterrupt:
        print("\n\nMonitor stopped.")
