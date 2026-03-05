"""
Gamification module for JAMF Dashboard.
Handles points, streaks, achievements, and leaderboard tracking.
"""

import json
import sqlite3
from datetime import datetime, timedelta

from config import BADGES
from database import db_lock, get_db
from analytics import is_school_day


def calculate_daily_points(trolley, readiness_pct, all_full_charge, usage_hrs, streak_days):
    """
    Calculate daily points for a trolley.
    Points = readiness_pct + (25 if all_full_charge else 0) + min(usage_hrs*10, 100) + min(streak*5, 50)
    """
    points = int(readiness_pct)  # 0-100 based on readiness
    if all_full_charge:
        points += 25  # Full charge bonus
    points += min(int(usage_hrs * 10), 100)  # Usage bonus, max 100
    points += min(streak_days * 5, 50)  # Streak bonus, max 50
    return points


def record_daily_snapshot(trolley, ready_count, total_count, avg_battery, usage_minutes):
    """Record a daily snapshot for trend tracking."""
    today = datetime.now().strftime('%Y-%m-%d')
    snapshot_time = datetime.now().isoformat()

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO daily_readiness
            (date, trolley, ready_count, total_count, avg_battery, total_usage_minutes, snapshot_time)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (today, trolley, ready_count, total_count, avg_battery, usage_minutes, snapshot_time))
        conn.commit()
        conn.close()


def award_points(trolley, points, reason):
    """Award points to a trolley."""
    today = datetime.now().strftime('%Y-%m-%d')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO trolley_points (trolley, points, reason, date)
            VALUES (?, ?, ?, ?)
        ''', (trolley, points, reason, today))
        conn.commit()
        conn.close()


def update_streak(trolley, is_ready):
    """Update streak for a trolley."""
    today = datetime.now().strftime('%Y-%m-%d')
    yesterday = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        # Get current streak data
        cursor.execute('SELECT current_streak, longest_streak, last_ready_date FROM trolley_streaks WHERE trolley = ?', (trolley,))
        row = cursor.fetchone()

        if row:
            current_streak, longest_streak, last_ready_date = row

            if is_ready:
                if last_ready_date == yesterday:
                    # Continue streak
                    current_streak += 1
                else:
                    # Start new streak
                    current_streak = 1

                longest_streak = max(current_streak, longest_streak)
                last_ready_date = today

                # Check for streak badges
                check_streak_badges(cursor, trolley, current_streak, today)
            else:
                # Only reset on school days
                if is_school_day():
                    current_streak = 0

            cursor.execute('''
                UPDATE trolley_streaks
                SET current_streak = ?, longest_streak = ?, last_ready_date = ?
                WHERE trolley = ?
            ''', (current_streak, longest_streak, last_ready_date, trolley))

        conn.commit()
        conn.close()


def check_streak_badges(cursor, trolley, streak, date):
    """Check and award streak badges."""
    badge_thresholds = [
        ('iron_charge_3', 3),
        ('iron_charge_5', 5),
        ('iron_charge_10', 10),
        ('iron_charge_20', 20)
    ]

    for badge_code, threshold in badge_thresholds:
        if streak >= threshold:
            badge = BADGES[badge_code]
            cursor.execute('''
                INSERT OR IGNORE INTO achievements
                (trolley, achievement_type, achievement_code, achievement_name, description, earned_date)
                VALUES (?, 'streak', ?, ?, ?, ?)
            ''', (trolley, badge_code, badge['name'], badge['description'], date))


def award_achievement(trolley, achievement_code, metadata=None):
    """Award an achievement to a trolley."""
    today = datetime.now().strftime('%Y-%m-%d')
    badge = BADGES.get(achievement_code, {})

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT OR IGNORE INTO achievements
            (trolley, achievement_type, achievement_code, achievement_name, description, earned_date, metadata)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (trolley, 'achievement', achievement_code, badge.get('name', ''),
              badge.get('description', ''), today, json.dumps(metadata) if metadata else None))
        conn.commit()
        conn.close()


def get_leaderboard():
    """Get trolley leaderboard with points, streaks, and rankings."""
    with db_lock:
        conn = get_db()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        # Get total points per trolley (last 30 days)
        thirty_days_ago = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')
        cursor.execute('''
            SELECT trolley, SUM(points) as total_points
            FROM trolley_points
            WHERE date >= ?
            GROUP BY trolley
            ORDER BY total_points DESC
        ''', (thirty_days_ago,))

        points_data = {row['trolley']: row['total_points'] for row in cursor.fetchall()}

        # Get streaks
        cursor.execute('SELECT trolley, current_streak, longest_streak FROM trolley_streaks')
        streak_data = {row['trolley']: {'current': row['current_streak'], 'longest': row['longest_streak']}
                       for row in cursor.fetchall()}

        # Get yesterday's ranking for movement calculation
        yesterday = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
        cursor.execute('''
            SELECT trolley, SUM(points) as total_points
            FROM trolley_points
            WHERE date >= ? AND date < ?
            GROUP BY trolley
            ORDER BY total_points DESC
        ''', ((datetime.now() - timedelta(days=31)).strftime('%Y-%m-%d'), yesterday))

        yesterday_ranks = {}
        for i, row in enumerate(cursor.fetchall(), 1):
            yesterday_ranks[row['trolley']] = i

        conn.close()

        # Build leaderboard
        leaderboard = []
        from devices import get_gamification_trolleys
        trolleys = get_gamification_trolleys()
        sorted_trolleys = sorted(trolleys, key=lambda t: points_data.get(t, 0), reverse=True)

        for rank, trolley in enumerate(sorted_trolleys, 1):
            yesterday_rank = yesterday_ranks.get(trolley, rank)
            movement = yesterday_rank - rank  # Positive = moved up

            leaderboard.append({
                'rank': rank,
                'trolley': trolley,
                'points': points_data.get(trolley, 0),
                'streak': streak_data.get(trolley, {'current': 0, 'longest': 0}),
                'movement': movement
            })

        return leaderboard


def get_streaks():
    """Get streak data for all trolleys."""
    with db_lock:
        conn = get_db()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM trolley_streaks')
        rows = cursor.fetchall()
        conn.close()

        return [dict(row) for row in rows]


def get_achievements(trolley=None, limit=50):
    """Get achievements, optionally filtered by trolley."""
    with db_lock:
        conn = get_db()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        if trolley:
            cursor.execute('''
                SELECT * FROM achievements
                WHERE trolley = ?
                ORDER BY earned_date DESC
                LIMIT ?
            ''', (trolley, limit))
        else:
            cursor.execute('''
                SELECT * FROM achievements
                ORDER BY earned_date DESC
                LIMIT ?
            ''', (limit,))

        rows = cursor.fetchall()
        conn.close()

        return [dict(row) for row in rows]


def get_challenges():
    """Get active and recent campus challenges."""
    today = datetime.now().strftime('%Y-%m-%d')

    with db_lock:
        conn = get_db()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM campus_challenges
            WHERE end_date IS NULL OR end_date >= ?
            ORDER BY is_completed ASC, start_date DESC
        ''', (today,))
        rows = cursor.fetchall()
        conn.close()

        return [dict(row) for row in rows]


def get_trends(period_days=30):
    """Get historical trend data."""
    start_date = (datetime.now() - timedelta(days=period_days)).strftime('%Y-%m-%d')

    with db_lock:
        conn = get_db()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute('''
            SELECT date, trolley, ready_count, total_count, avg_battery, total_usage_minutes
            FROM daily_readiness
            WHERE date >= ?
            ORDER BY date ASC, trolley
        ''', (start_date,))
        rows = cursor.fetchall()
        conn.close()

        return [dict(row) for row in rows]


def get_heatmap_data():
    """Get usage heatmap data (hour x day of week)."""
    # This would require more detailed usage logging
    # For now, return mock structure
    seven_days_ago = (datetime.now() - timedelta(days=7)).strftime('%Y-%m-%d')

    with db_lock:
        conn = get_db()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        # Get daily usage by date
        cursor.execute('''
            SELECT date, SUM(total_usage_minutes) as total_minutes
            FROM device_daily_stats
            WHERE date >= ?
            GROUP BY date
            ORDER BY date
        ''', (seven_days_ago,))
        rows = cursor.fetchall()
        conn.close()

        # Build heatmap (simplified - just by day)
        heatmap = {}
        for row in rows:
            heatmap[row['date']] = row['total_minutes']

        return heatmap


def get_fleet_readiness():
    """Get current fleet readiness status.

    First tries to get data from the database (populated by scheduler).
    If no database data, fetches real-time data from JAMF API.
    """
    from devices import TROLLEY_DATA
    from jamf_client import jamf_api_get

    today = datetime.now().strftime('%Y-%m-%d')

    # Try database first
    with db_lock:
        conn = get_db()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute('''
            SELECT trolley, ready_count, total_count, avg_battery
            FROM daily_readiness
            WHERE date = ?
        ''', (today,))
        rows = cursor.fetchall()
        conn.close()

        if rows:
            total_ready = sum(row['ready_count'] for row in rows)
            total_devices = sum(row['total_count'] for row in rows)

            return {
                'readiness_percent': round((total_ready / total_devices * 100) if total_devices > 0 else 0),
                'ready_count': total_ready,
                'total_count': total_devices,
                'online_count': total_devices,  # If in DB, assume online
                'low_battery_count': total_devices - total_ready,
                'by_trolley': {row['trolley']: {'ready': row['ready_count'], 'total': row['total_count'],
                                                 'avg_battery': row['avg_battery']} for row in rows}
            }

    # No database data - use device info cache (refreshes from JAMF if stale)
    try:
        from jamf_client import get_all_devices_with_os

        # Get device info from cache (will refresh if older than 1 hour)
        fleet_devices = get_all_devices_with_os()

        if not fleet_devices:
            return {'readiness_percent': 0, 'ready_count': 0, 'total_count': 75,
                    'online_count': 0, 'low_battery_count': 0, 'by_trolley': {}}

        # Calculate readiness from cached data
        ready_count = 0
        online_count = 0
        low_battery_count = 0
        from devices import get_trolley_names
        by_trolley = {t: {'ready': 0, 'total': 0, 'batteries': []} for t in get_trolley_names()}

        now = datetime.now()
        for device in fleet_devices:
            serial = device.get('serial_number')
            trolley_info = TROLLEY_DATA.get(serial, {})
            trolley = trolley_info.get('trolley', 'Unknown')

            battery = device.get('battery_level')
            last_update = device.get('last_inventory_update')

            # Check if online (contacted in last 24h)
            is_online = False
            if last_update:
                try:
                    if 'T' in str(last_update):
                        last_dt = datetime.fromisoformat(str(last_update).replace('Z', '+00:00')).replace(tzinfo=None)
                    else:
                        last_dt = datetime.strptime(str(last_update), '%Y-%m-%d %H:%M:%S')
                    hours_since = (now - last_dt).total_seconds() / 3600
                    is_online = hours_since < 24
                except:
                    is_online = True  # Assume online if parse fails

            if is_online:
                online_count += 1

            # Ready = online and battery >= 30%
            is_ready = is_online and battery is not None and battery >= 30

            if battery is not None and battery < 30:
                low_battery_count += 1

            if is_ready:
                ready_count += 1

            # Track by trolley
            if trolley in by_trolley:
                by_trolley[trolley]['total'] += 1
                if is_ready:
                    by_trolley[trolley]['ready'] += 1
                if battery is not None:
                    by_trolley[trolley]['batteries'].append(battery)

        # Calculate averages
        for t in by_trolley:
            batts = by_trolley[t].pop('batteries', [])
            by_trolley[t]['avg_battery'] = round(sum(batts) / len(batts)) if batts else 0

        total_count = len(fleet_devices) if fleet_devices else 75
        readiness_percent = round((ready_count / total_count * 100) if total_count > 0 else 0)

        return {
            'readiness_percent': readiness_percent,
            'ready_count': ready_count,
            'total_count': total_count,
            'online_count': online_count,
            'low_battery_count': low_battery_count,
            'by_trolley': by_trolley
        }

    except Exception as e:
        print(f"[ERROR] get_fleet_readiness: {e}")
        return {'readiness_percent': 0, 'ready_count': 0, 'total_count': 75,
                'online_count': 0, 'low_battery_count': 0, 'by_trolley': {}}


def get_device_analytics(serial_number):
    """Get analytics for a specific device."""
    thirty_days_ago = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')

    with db_lock:
        conn = get_db()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute('''
            SELECT date, total_usage_minutes, sessions_count
            FROM device_daily_stats
            WHERE serial_number = ? AND date >= ?
            ORDER BY date DESC
        ''', (serial_number, thirty_days_ago))
        rows = cursor.fetchall()
        conn.close()

        if not rows:
            return {'serial_number': serial_number, 'usage_history': [], 'total_usage_30d': 0}

        history = [dict(row) for row in rows]
        total_usage = sum(row['total_usage_minutes'] for row in rows)

        return {
            'serial_number': serial_number,
            'usage_history': history,
            'total_usage_30d': total_usage,
            'avg_daily_usage': total_usage / len(rows) if rows else 0
        }
