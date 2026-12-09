#!/usr/bin/env python3
"""Monitor live simulation in real-time."""
import requests
import json
import time
from datetime import datetime

API_BASE = "http://localhost:5000/api"

def get_status():
    """Get current status."""
    try:
        r = requests.get(f"{API_BASE}/status", timeout=5)
        return r.json() if r.status_code == 200 else None
    except:
        return None

def get_rooms():
    """Get room status."""
    try:
        r = requests.get(f"{API_BASE}/rooms", timeout=5)
        return r.json() if r.status_code == 200 else None
    except:
        return None

def get_activities(limit=10):
    """Get recent activities."""
    try:
        r = requests.get(f"{API_BASE}/activity?limit={limit}", timeout=5)
        return r.json() if r.status_code == 200 else {}
    except:
        return {}

def print_status():
    """Print current system status."""
    status = get_status()
    if not status:
        print("❌ API not responding")
        return
    
    print(f"\n{'='*80}")
    print(f"⏰ Time: {datetime.now().strftime('%H:%M:%S')} | 🏨 Hotel Time: {status.get('hotel_time')}")
    print(f"{'='*80}")
    
    # Simulation status
    print(f"🟢 Simulation: {'ACTIVE' if status.get('simulation_active') else 'PAUSED'}")
    print(f"📡 API Connected: {'YES' if status.get('api_connected') else 'NO'}")
    
    # Room stats
    print(f"\n📊 Room Stats (Total: {status.get('room_count')}):")
    for stat in status.get('room_stats', []):
        occ = stat['occupancy_status']
        clean = stat['cleanliness_status']
        maint = stat['maintenance_status']
        count = stat['count']
        print(f"   {count:2d} rooms: {occ:7s} | {clean:5s} | {maint:7s}")
    
    # Staff status
    print(f"\n👥 Staff Availability:")
    print(f"   Cleaners: {status.get('cleaners_total') - status.get('cleaners_busy')}/{status.get('cleaners_total')} available")
    print(f"   Technician: {'Free' if not status.get('technician_busy') else 'Busy'}")
    
    # Queues
    print(f"\n📋 Work Queues:")
    print(f"   Cleaning queue: {status.get('cleaning_queue_size')} jobs")
    print(f"   Repair queue: {status.get('repair_queue_size')} jobs")
    
    # Recent activity
    print(f"\n📝 Recent Activity:")
    activities = get_activities(10)
    for activity in activities.get('activities', [])[-5:]:
        ts = activity['timestamp'].split('T')[1].split('.')[0]
        action = activity['action']
        status_str = '✅' if activity['status'] == 'success' else '❌'
        print(f"   {ts} {status_str} {action}")

if __name__ == "__main__":
    while True:
        print_status()
        time.sleep(10)
