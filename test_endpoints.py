#!/usr/bin/env python3
"""Test all DevStay endpoints"""
import requests
import json

BASE = "http://localhost:5000"

print("\n" + "="*70)
print("DEVSTAY - API ENDPOINT TEST")
print("="*70)

endpoints = [
    ("/api/status", "Status"),
    ("/api/rooms", "Rooms"),
    ("/api/bookings", "Bookings"),
    ("/api/jobs/cleaning", "Cleaning Jobs"),
    ("/api/jobs/repair", "Repair Jobs"),
    ("/api/messages", "Guest Messages"),
    ("/api/inspections", "Inspections"),
]

for endpoint, name in endpoints:
    try:
        resp = requests.get(BASE + endpoint)
        status = "✅" if resp.status_code == 200 else "⚠️"
        data = resp.json()
        
        print(f"\n{status} {name}")
        print(f"   Status Code: {resp.status_code}")
        
        # Count items
        if isinstance(data, dict):
            if "hotel_time" in data:
                print(f"   Hotel Time: {data['hotel_time']}")
            if "simulation_active" in data:
                print(f"   Simulation: {data['simulation_active']}")
            # Count main data arrays
            for key in data:
                if isinstance(data[key], list):
                    print(f"   {key}: {len(data[key])} items")
        
    except Exception as e:
        print(f"\n❌ {name}: {e}")

print("\n" + "="*70)
