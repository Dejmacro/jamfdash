"""
Background Scheduler for JAMF Dashboard.
Handles periodic tasks like device polling, cache warming, and cleanup.
"""

import sqlite3
import threading
import time
from datetime import datetime, timedelta

from config import (
    DB_PATH, SCHOOL_START_HOUR, SCHOOL_END_HOUR,
    BATTERY_POLL_INTERVAL_MINUTES, DATA_RETENTION_DAYS
)
from database import db_lock, get_db
from devices import TROLLEY_DATA


# Additional scheduler timing (not in config as they're less likely to need changing)
IOS_CACHE_REFRESH_HOUR = 5  # 5 AM daily
CLEANUP_HOUR = 3  # 3 AM daily


class BackgroundScheduler:
    """Simple background scheduler for periodic tasks."""

    def __init__(self):
        self.running = False
        self.thread = None
        self.last_battery_poll = None
        self.last_ios_refresh = None
        self.last_cleanup = None

    def start(self):
        """Start the scheduler in a background thread."""
        if self.running:
            return

        self.running = True
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        print("[SCHEDULER] Background scheduler started")

    def stop(self):
        """Stop the scheduler."""
        self.running = False
        if self.thread:
            self.thread.join(timeout=5)
        print("[SCHEDULER] Background scheduler stopped")

    def _run_loop(self):
        """Main scheduler loop - checks every minute what tasks need to run."""
        while self.running:
            try:
                now = datetime.now()

                # Battery polling during school hours
                if self._should_poll_batteries(now):
                    self._poll_device_batteries()
                    self.last_battery_poll = now
                    # Update daily stats after battery poll (aggregates usage sessions)
                    self._update_daily_stats()

                # iOS version cache refresh (daily at configured hour)
                if self._should_refresh_ios_cache(now):
                    self._refresh_ios_version_cache()
                    self.last_ios_refresh = now

                # Data cleanup (daily at configured hour)
                if self._should_run_cleanup(now):
                    self._cleanup_old_data()
                    self.last_cleanup = now

                # Sleep for 1 minute before checking again
                time.sleep(60)

            except Exception as e:
                ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                print(f"[{ts}] [SCHEDULER] Error in scheduler loop: {e}")
                time.sleep(60)

    def _is_school_hours(self, dt):
        """Check if current time is during school hours (weekdays only)."""
        # Monday = 0, Sunday = 6
        if dt.weekday() >= 5:  # Saturday or Sunday
            return False
        return SCHOOL_START_HOUR <= dt.hour < SCHOOL_END_HOUR

    def _should_poll_batteries(self, now):
        """Check if we should poll device batteries."""
        if not self._is_school_hours(now):
            return False

        if self.last_battery_poll is None:
            return True

        elapsed = (now - self.last_battery_poll).total_seconds() / 60
        return elapsed >= BATTERY_POLL_INTERVAL_MINUTES

    def _should_refresh_ios_cache(self, now):
        """Check if we should refresh the iOS version cache."""
        if now.hour != IOS_CACHE_REFRESH_HOUR:
            return False

        if self.last_ios_refresh is None:
            return True

        # Only run once per day
        return now.date() > self.last_ios_refresh.date()

    def _should_run_cleanup(self, now):
        """Check if we should run data cleanup."""
        if now.hour != CLEANUP_HOUR:
            return False

        if self.last_cleanup is None:
            return True

        # Only run once per day
        return now.date() > self.last_cleanup.date()

    def _poll_device_batteries(self):
        """Poll battery levels for all fleet devices and update device info cache."""
        from jamf_client import jamf_api_get

        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        print(f"[{ts}] [SCHEDULER] Starting battery poll for fleet devices...")

        trolley_serials = set(TROLLEY_DATA.keys())
        readings_recorded = 0
        sessions_started = 0
        sessions_ended = 0
        cache_updated = 0

        try:
            # Get all mobile devices
            data = jamf_api_get('JSSResource/mobiledevices')
            if not data:
                print(f"[{ts}] [SCHEDULER] Failed to fetch device list")
                return

            devices = data.get('mobile_devices', [])

            # Filter to fleet devices only
            fleet_devices = [d for d in devices if d.get('serial_number') in trolley_serials]
            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

            # Fetch detailed info for each device with rate limiting
            for i, device in enumerate(fleet_devices):
                try:
                    device_id = device.get('id')
                    serial = device.get('serial_number')

                    # Get detailed device info including battery
                    details = jamf_api_get(f'JSSResource/mobiledevices/id/{device_id}')
                    if not details:
                        time.sleep(0.2)
                        continue

                    general = details.get('mobile_device', {}).get('general', {})
                    battery_level = general.get('battery_level')
                    os_version = general.get('os_version', 'Unknown')
                    last_update = general.get('last_inventory_update_utc') or general.get('last_inventory_update')

                    # Update device info cache
                    with db_lock:
                        conn = get_db()
                        cursor = conn.cursor()
                        cursor.execute('''
                            INSERT OR REPLACE INTO device_info_cache
                            (device_id, serial_number, name, os_version, battery_level,
                             last_inventory_update, model, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ''', (
                            device_id,
                            serial,
                            general.get('name') or general.get('device_name'),
                            os_version,
                            battery_level,
                            last_update,
                            general.get('model'),
                            now_str
                        ))
                        conn.commit()
                        conn.close()
                    cache_updated += 1

                    if battery_level is not None:
                        # Record battery reading
                        self._record_battery_reading(device_id, serial, battery_level)
                        readings_recorded += 1

                        # Track usage sessions based on battery changes
                        session_result = self._track_usage_session(device_id, serial, battery_level)
                        if session_result == 'started':
                            sessions_started += 1
                        elif session_result == 'ended':
                            sessions_ended += 1

                except Exception as e:
                    print(f"[{ts}] [SCHEDULER] Error polling device {device.get('serial_number')}: {e}")
                    time.sleep(1)  # Longer delay on error

                # Rate limit: 200ms between requests
                if i < len(fleet_devices) - 1:
                    time.sleep(0.2)

            print(f"[{ts}] [SCHEDULER] Battery poll complete: {readings_recorded} readings, "
                  f"{cache_updated} cache updates, {sessions_started} sessions started, {sessions_ended} sessions ended")

        except Exception as e:
            print(f"[{ts}] [SCHEDULER] Error in battery poll: {e}")

    def _record_battery_reading(self, device_id, serial_number, battery_level):
        """Record a battery reading to the database."""
        with db_lock:
            conn = get_db()
            cursor = conn.cursor()

            cursor.execute('''
                INSERT INTO battery_readings (device_id, serial_number, battery_level, timestamp)
                VALUES (?, ?, ?, datetime('now'))
            ''', (device_id, serial_number, battery_level))

            conn.commit()
            conn.close()

    def _track_usage_session(self, device_id, serial_number, current_battery):
        """Track device usage sessions based on battery level changes.

        Logic:
        - If battery is dropping (not at high level) and no active session -> start session (device in use)
        - If battery is rising OR at high level (95%+) and active session -> end session
        - Devices at 95%+ battery are considered "on charger" even if not rising

        Returns: 'started', 'ended', or None
        """
        with db_lock:
            conn = get_db()
            cursor = conn.cursor()

            # Get the last two battery readings for this device
            cursor.execute('''
                SELECT battery_level, timestamp
                FROM battery_readings
                WHERE device_id = ?
                ORDER BY timestamp DESC
                LIMIT 2
            ''', (device_id,))

            readings = cursor.fetchall()

            if len(readings) < 2:
                conn.close()
                return None

            current_level = readings[0][0]
            previous_level = readings[1][0]

            # Handle None battery levels (device may not report battery)
            if current_level is None or previous_level is None:
                conn.close()
                return None

            # Check for active session
            cursor.execute('''
                SELECT id, start_battery, start_time
                FROM usage_sessions
                WHERE device_id = ? AND is_active = 1
                ORDER BY start_time DESC
                LIMIT 1
            ''', (device_id,))

            active_session = cursor.fetchone()

            result = None

            # High battery threshold - devices at or above this are considered "on charger"
            HIGH_BATTERY_THRESHOLD = 95

            # Battery dropping significantly AND not at high level (device in use, not charging)
            if current_level < previous_level - 2 and current_level < HIGH_BATTERY_THRESHOLD:
                if not active_session:
                    # Start a new session
                    cursor.execute('''
                        INSERT INTO usage_sessions
                        (device_id, serial_number, start_time, start_battery, is_active)
                        VALUES (?, ?, datetime('now'), ?, 1)
                    ''', (device_id, serial_number, current_level))
                    result = 'started'

            # Battery rising (device is charging) OR device at high battery level (95%+)
            # High battery means device is likely on charger and fully/nearly charged
            elif current_level > previous_level + 2 or current_level >= HIGH_BATTERY_THRESHOLD:
                if active_session:
                    # End the active session
                    cursor.execute('''
                        UPDATE usage_sessions
                        SET end_time = datetime('now'),
                            end_battery = ?,
                            is_active = 0
                        WHERE id = ?
                    ''', (current_level, active_session[0]))
                    result = 'ended'

            # Also check for stale sessions - if session has been active for more than 8 hours
            # and battery is stable/high, auto-close it (device probably returned to charger)
            if active_session and result is None:
                cursor.execute('''
                    SELECT (julianday('now') - julianday(?)) * 24 as hours_active
                ''', (active_session[2],))
                hours = cursor.fetchone()[0]

                if hours and hours > 8 and current_level >= 80:
                    # Stale session with good battery - close it
                    cursor.execute('''
                        UPDATE usage_sessions
                        SET end_time = datetime('now'),
                            end_battery = ?,
                            is_active = 0
                        WHERE id = ?
                    ''', (current_level, active_session[0]))
                    result = 'ended_stale'

            conn.commit()
            conn.close()

            return result

    def _refresh_ios_version_cache(self):
        """Pre-warm the iOS version cache by fetching from APIs."""
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        print(f"[{ts}] [SCHEDULER] Refreshing iOS version cache...")

        try:
            from analytics import (
                _ios_release_cache, _ios_support_cache,
                fetch_ios_releases, fetch_ios_support_info
            )

            # Clear caches to force refresh
            _ios_release_cache['data'] = None
            _ios_release_cache['fetched_at'] = None
            _ios_support_cache['data'] = None
            _ios_support_cache['fetched_at'] = None

            # Fetch fresh data
            releases = fetch_ios_releases()
            support = fetch_ios_support_info()

            releases_count = len(releases) if releases else 0
            support_count = len(support) if support else 0

            print(f"[{ts}] [SCHEDULER] iOS cache refreshed: {releases_count} versions, "
                  f"{support_count} support entries")

        except Exception as e:
            print(f"[{ts}] [SCHEDULER] Error refreshing iOS cache: {e}")

    def _cleanup_old_data(self):
        """Clean up old data from the database."""
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        print(f"[{ts}] [SCHEDULER] Running data cleanup...")

        cutoff_date = (datetime.now() - timedelta(days=DATA_RETENTION_DAYS)).strftime('%Y-%m-%d')

        try:
            with db_lock:
                conn = get_db()
                cursor = conn.cursor()

                # Clean old battery readings
                cursor.execute('''
                    DELETE FROM battery_readings
                    WHERE date(timestamp) < ?
                ''', (cutoff_date,))
                battery_deleted = cursor.rowcount

                # Clean old usage sessions
                cursor.execute('''
                    DELETE FROM usage_sessions
                    WHERE date(start_time) < ? AND is_active = 0
                ''', (cutoff_date,))
                sessions_deleted = cursor.rowcount

                # Clean old device daily stats
                cursor.execute('''
                    DELETE FROM device_daily_stats
                    WHERE date < ?
                ''', (cutoff_date,))
                stats_deleted = cursor.rowcount

                # Clean old completed bulk operations
                cursor.execute('''
                    DELETE FROM bulk_operations
                    WHERE date(started_at) < ? AND is_complete = 1
                ''', (cutoff_date,))
                ops_deleted = cursor.rowcount

                # Clean old device commands (orphaned by deleted operations)
                cursor.execute('''
                    DELETE FROM device_commands
                    WHERE operation_id NOT IN (SELECT operation_id FROM bulk_operations)
                ''', ())
                cmds_deleted = cursor.rowcount

                conn.commit()
                conn.close()

            print(f"[{ts}] [SCHEDULER] Cleanup complete: "
                  f"{battery_deleted} readings, {sessions_deleted} sessions, "
                  f"{stats_deleted} daily stats, {ops_deleted} operations, "
                  f"{cmds_deleted} commands deleted")

        except Exception as e:
            print(f"[{ts}] [SCHEDULER] Error in cleanup: {e}")

    def _update_daily_stats(self):
        """Aggregate usage sessions into daily statistics.

        This is called periodically to keep daily stats up to date.
        """
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        today = datetime.now().strftime('%Y-%m-%d')

        try:
            with db_lock:
                conn = get_db()
                cursor = conn.cursor()

                # Get all devices with sessions today
                cursor.execute('''
                    SELECT device_id, serial_number,
                           COUNT(*) as session_count,
                           SUM(
                               CAST((julianday(COALESCE(end_time, datetime('now'))) -
                                     julianday(start_time)) * 24 * 60 AS INTEGER)
                           ) as total_minutes
                    FROM usage_sessions
                    WHERE date(start_time) = ?
                    GROUP BY device_id
                ''', (today,))

                rows = cursor.fetchall()

                for device_id, serial, session_count, total_minutes in rows:
                    cursor.execute('''
                        INSERT OR REPLACE INTO device_daily_stats
                        (date, device_id, serial_number, total_usage_minutes, sessions_count)
                        VALUES (?, ?, ?, ?, ?)
                    ''', (today, device_id, serial, total_minutes or 0, session_count))

                conn.commit()
                conn.close()

                if rows:
                    print(f"[{ts}] [SCHEDULER] Updated daily stats for {len(rows)} devices")

        except Exception as e:
            print(f"[{ts}] [SCHEDULER] Error updating daily stats: {e}")


# Singleton scheduler instance
_scheduler = None


def get_scheduler():
    """Get the singleton scheduler instance."""
    global _scheduler
    if _scheduler is None:
        _scheduler = BackgroundScheduler()
    return _scheduler


def start_scheduler():
    """Start the background scheduler."""
    scheduler = get_scheduler()
    scheduler.start()


def stop_scheduler():
    """Stop the background scheduler."""
    scheduler = get_scheduler()
    scheduler.stop()
