import sys

# Read the file
with open('app.py', 'r') as f:
    content = f.read()

# Find the insertion point (before "if __name__")
insert_point = content.rfind('if __name__ == "__main__":')

# New endpoints to add
new_endpoints = '''

@app.route("/api/activity")
def get_activity():
    """Get recent activity log."""
    try:
        from activity_log import activity_log
        limit = request.args.get('limit', 100, type=int)
        activities = activity_log.get_recent(limit)
        return jsonify({
            "activities": activities,
            "total": len(activities),
            "timestamp": datetime.utcnow().isoformat()
        })
    except Exception as e:
        logger.error(f"Error getting activity: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/connection-status")
def get_connection_status():
    """Get current connection status."""
    try:
        status = api.get_connection_status()
        return jsonify(status)
    except Exception as e:
        logger.error(f"Error getting connection status: {e}")
        return jsonify({"error": str(e)}), 500


'''

# Insert the new endpoints
new_content = content[:insert_point] + new_endpoints + content[insert_point:]

# Write back
with open('app.py', 'w') as f:
    f.write(new_content)

print("✓ Added activity log endpoints to app.py")
