#!/usr/bin/env python3
"""Test live API connectivity and automation"""
import os
import sys
sys.path.insert(0, '/Users/devanshsharma/Desktop/Codes/job\ assignments/Azzurro')

from dotenv import load_dotenv
from hotel_api import HotelAPI
import json

load_dotenv()

api = HotelAPI()

print("\n" + "="*70)
print("DEVSTAY - LIVE API CONNECTIVITY TEST")
print("="*70)

# Test 1: Status
print("\n📡 TEST 1: Get Status")
print("-" * 70)
try:
    status = api.get_status()
    if status:
        print(f"✅ Connected to API")
        print(f"   Hotel Time: {status.get('hotelTime', 'N/A')}")
        print(f"   Simulation Active: {status.get('simulationActive', False)}")
        print(f"   Day Started: {status.get('dayStartedAt', 'N/A')}")
        print(f"   Day Ends: {status.get('dayEndsAt', 'N/A')}")
        print(f"   Full Response:")
        print(json.dumps(status, indent=2))
    else:
        print(f"⚠️  API returned None (simulation may not be running)")
except Exception as e:
    print(f"❌ Error: {e}")

# Test 2: Rooms
print("\n📡 TEST 2: Get Rooms")
print("-" * 70)
try:
    rooms = api.get_rooms()
    if rooms:
        print(f"✅ Retrieved {len(rooms)} rooms")
        print(f"   Sample rooms:")
        for room in rooms[:3]:
            print(f"      Room {room.get('number')}: {room.get('status')} ({room.get('type')})")
    else:
        print(f"⚠️  API returned None")
except Exception as e:
    print(f"❌ Error: {e}")

# Test 3: Bookings
print("\n📡 TEST 3: Get Bookings")
print("-" * 70)
try:
    bookings = api.get_bookings()
    if bookings:
        print(f"✅ Retrieved {len(bookings)} bookings")
        print(f"   Sample bookings:")
        for booking in bookings[:3]:
            print(f"      Booking {booking.get('id')}: {booking.get('guestName')} -> Room {booking.get('roomNumber')} ({booking.get('status')})")
    else:
        print(f"⚠️  API returned None")
except Exception as e:
    print(f"❌ Error: {e}")

# Test 4: Events
print("\n📡 TEST 4: Get Events")
print("-" * 70)
try:
    events = api.get_events(after=0)
    if events:
        print(f"✅ Retrieved {len(events)} events")
        for event in events[:5]:
            print(f"      [{event.get('id')}] {event.get('type')}: {event.get('description', '')[:60]}")
    else:
        print(f"⚠️  API returned None")
except Exception as e:
    print(f"❌ Error: {e}")

print("\n" + "="*70)
print("API Test Complete")
print("="*70)
