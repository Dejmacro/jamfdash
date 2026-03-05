#!/usr/bin/env python3
"""
JAMF Dashboard - Entry Point
Monitoring and gamification dashboard for school iPad fleet.
"""

import threading
import time
from http.server import HTTPServer

from config import (
    JAMF_URL, CLIENT_ID, CLIENT_SECRET, DB_PATH, PORT,
    COMMAND_POLL_INTERVAL_SECONDS, SCHEDULER_ENABLED,
    SCHOOL_START_HOUR, SCHOOL_END_HOUR, BATTERY_POLL_INTERVAL_MINUTES
)
from database import init_db
from server import ProxyHandler
from scheduler import start_scheduler


def background_command_tracker():
    """Background thread that polls for command outcomes.

    This allows users to navigate freely while bulk operations are tracked.
    """
    from command_tracker import check_command_outcomes, get_active_operations
    from datetime import datetime

    print("[BACKGROUND] Command tracker started")

    while True:
        try:
            # Only poll if there are active operations
            active_ops = get_active_operations()

            if active_ops:
                ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                print(f"[{ts}] [BACKGROUND] Checking {len(active_ops)} active operations")
                check_command_outcomes()

            # Sleep for the poll interval
            time.sleep(COMMAND_POLL_INTERVAL_SECONDS)

        except Exception as e:
            ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            print(f"[{ts}] [BACKGROUND] Error in tracker: {e}")
            time.sleep(COMMAND_POLL_INTERVAL_SECONDS)


def main():
    print("=" * 60)
    print("JAMF Dashboard Proxy Server")
    print("=" * 60)
    print(f"JAMF URL: {JAMF_URL}")
    print(f"Credentials: {'Configured' if CLIENT_ID and CLIENT_SECRET else 'MISSING!'}")
    print(f"Database: {DB_PATH}")
    print(f"Server: http://localhost:{PORT}")
    print(f"Dashboard: http://localhost:{PORT}/jamfdash.html")
    print(f"Bulk Ops: http://localhost:{PORT}/bulk.html")
    print(f"Analytics: http://localhost:{PORT}/analytics.html")
    print("-" * 60)
    print("Background Tasks:")
    print(f"  Command Tracker: Polling every {COMMAND_POLL_INTERVAL_SECONDS}s")
    if SCHEDULER_ENABLED:
        print(f"  Device Polling: Every {BATTERY_POLL_INTERVAL_MINUTES}min (school hours {SCHOOL_START_HOUR}:00-{SCHOOL_END_HOUR}:00)")
        print(f"  iOS Cache: Daily refresh at 5:00 AM")
        print(f"  Data Cleanup: Daily at 3:00 AM")
    else:
        print(f"  Scheduler: DISABLED (set SCHEDULER_ENABLED=true to enable)")
    print("=" * 60)

    if not CLIENT_ID or not CLIENT_SECRET:
        print("\nWARNING: Set environment variables before starting:")
        print("  export JAMF_CLIENT_ID='your-client-id'")
        print("  export JAMF_CLIENT_SECRET='your-client-secret'")
        print()

    # Ensure data directory exists
    import os
    db_dir = os.path.dirname(DB_PATH)
    if db_dir and not os.path.exists(db_dir):
        os.makedirs(db_dir, exist_ok=True)
        print(f"[INIT] Created data directory: {db_dir}")

    # Initialize database
    try:
        init_db()
    except Exception as e:
        print(f"[DB] Warning: Could not initialize database: {e}")
        print("[DB] Gamification features may be unavailable")

    # Start background command tracker thread
    tracker_thread = threading.Thread(target=background_command_tracker, daemon=True)
    tracker_thread.start()

    # Start background scheduler (device polling, cache warming, cleanup)
    if SCHEDULER_ENABLED:
        start_scheduler()
    else:
        print("[SCHEDULER] Background scheduler is disabled")

    HTTPServer(('0.0.0.0', PORT), ProxyHandler).serve_forever()


if __name__ == '__main__':
    main()
