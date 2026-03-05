"""
Analytics module for JAMF Dashboard.
Provides fleet statistics, usage tracking, and problem detection.
"""

import json
import sqlite3
import urllib.request
import urllib.error
from datetime import datetime, timedelta

from config import DB_PATH
from devices import TROLLEY_DATA
from jamf_client import jamf_api_get, get_all_devices_with_os


# Fallback iOS release dates - used when API fetch fails
IOS_RELEASE_DATES_FALLBACK = {
    '18.3': '2025-01-27',
    '18.2.1': '2024-12-19',
    '18.2': '2024-12-11',
    '18.1.1': '2024-11-19',
    '18.1': '2024-10-28',
    '18.0.1': '2024-10-03',
    '18.0': '2024-09-16',
    '17.7.2': '2024-11-19',
    '17.7.1': '2024-10-28',
    '17.7': '2024-09-16',
    '17.6.1': '2024-08-07',
    '17.6': '2024-07-29',
    '17.5.1': '2024-05-20',
    '17.5': '2024-05-13',
    '17.4.1': '2024-03-21',
    '17.4': '2024-03-05',
    '17.3.1': '2024-02-08',
    '17.3': '2024-01-22',
    '17.2.1': '2023-12-19',
    '17.2': '2023-12-11',
    '17.1.2': '2023-11-30',
    '17.1.1': '2023-11-07',
    '17.1': '2023-10-25',
    '17.0.3': '2023-10-04',
    '17.0.2': '2023-09-26',
    '17.0.1': '2023-09-21',
    '17.0': '2023-09-18',
    '16.7.10': '2024-07-29',
    '16.7.9': '2024-07-08',
    '16.7.8': '2024-05-13',
    '16.7.7': '2024-03-05',
    '16.7.6': '2024-03-05',
    '16.7.5': '2024-01-22',
    '16.7.4': '2023-12-19',
    '16.7.3': '2023-12-11',
    '16.7.2': '2023-10-25',
    '16.7.1': '2023-10-10',
    '16.7': '2023-09-21',
    '16.6.1': '2023-09-07',
    '16.6': '2023-07-24',
}

# Cache for iOS release API responses (check once daily)
_ios_release_cache = {
    'data': None,
    'fetched_at': None,
    'cache_hours': 24
}

# Cache for iOS support info API responses (check once daily)
_ios_support_cache = {
    'data': None,
    'fetched_at': None,
    'cache_hours': 24
}


def fetch_ios_releases():
    """Fetch iOS release data from IPSW.me API with caching."""
    cache = _ios_release_cache

    # Return cached data if still valid
    if cache['data'] and cache['fetched_at']:
        age = datetime.now() - cache['fetched_at']
        if age < timedelta(hours=cache['cache_hours']):
            return cache['data']

    try:
        url = 'https://api.ipsw.me/v2.1/firmwares.json/condensed'
        req = urllib.request.Request(url, headers={'User-Agent': 'JAMFDash/1.0'})
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())

        # Extract iOS versions for iPhones (most representative for iOS versions)
        ios_versions = {}
        for device_id, device_data in data.get('devices', {}).items():
            if not device_id.startswith('iPhone'):
                continue
            for firmware in device_data.get('firmwares', []):
                version = firmware.get('version')
                # Accept iOS versions 15.x and above (filter out very old versions)
                if version:
                    try:
                        major = int(version.split('.')[0])
                        if major < 15:
                            continue
                    except (ValueError, IndexError):
                        continue
                    upload_date = firmware.get('uploaddate', '')
                    if version not in ios_versions or upload_date > ios_versions[version]:
                        ios_versions[version] = upload_date

        # Convert to list sorted by version
        releases = []
        for version, date_str in ios_versions.items():
            try:
                # Parse RFC3339 date
                release_date = datetime.fromisoformat(date_str.replace('Z', '+00:00'))
                releases.append({
                    'version': version,
                    'release_date': release_date.strftime('%Y-%m-%d'),
                    'days_old': (datetime.now() - release_date.replace(tzinfo=None)).days
                })
            except Exception:
                pass

        # Sort by release date (most recent first), not version number
        # This ensures we get the actual latest release, not just highest version number
        releases.sort(key=lambda x: x.get('release_date', ''), reverse=True)

        # Update cache
        cache['data'] = releases
        cache['fetched_at'] = datetime.now()

        print(f"[INFO] Fetched {len(releases)} iOS versions from IPSW.me")
        return releases

    except Exception as e:
        print(f"[WARN] Failed to fetch iOS releases from IPSW.me: {e}")
        # Return cached data if available, even if stale
        if cache['data']:
            return cache['data']
        return None


def get_latest_ios_version():
    """Get the latest available iOS version from API."""
    releases = fetch_ios_releases()
    if releases:
        return releases[0]
    return None


def fetch_ios_support_info():
    """Fetch iOS support/EOL info from endoflife.date."""
    cache = _ios_support_cache

    # Return cached data if still valid
    if cache['data'] and cache['fetched_at']:
        age = datetime.now() - cache['fetched_at']
        if age < timedelta(hours=cache['cache_hours']):
            return cache['data']

    try:
        url = 'https://endoflife.date/api/ios.json'
        req = urllib.request.Request(url, headers={'User-Agent': 'JAMFDash/1.0'})
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())

        # Map major versions to support status
        support_info = {}
        for entry in data:
            major = str(entry.get('cycle'))
            support_info[major] = {
                'eol': entry.get('eol'),  # False if still supported, or date string
                'latest': entry.get('latest'),
                'release_date': entry.get('releaseDate'),
                'support_ends': entry.get('support')  # When active support ended
            }

        # Update cache
        cache['data'] = support_info
        cache['fetched_at'] = datetime.now()

        print(f"[INFO] Fetched support info for {len(support_info)} iOS major versions from endoflife.date")
        return support_info

    except Exception as e:
        print(f"[WARN] Failed to fetch iOS support info from endoflife.date: {e}")
        # Return cached data if available
        if cache['data']:
            return cache['data']
        return None


def calculate_versions_behind(fleet_latest, api_latest):
    """Calculate how many versions behind the fleet is from the latest available."""
    if not api_latest or not fleet_latest:
        return None

    # Handle "Unknown" fleet version
    if fleet_latest == 'Unknown' or fleet_latest.lower() == 'unknown':
        return None

    api_version = api_latest.get('version') if isinstance(api_latest, dict) else api_latest
    if not api_version:
        return None

    if fleet_latest == api_version:
        return 0

    # Fetch all releases to count versions between
    releases = fetch_ios_releases()
    if not releases:
        return None

    # Find positions
    api_pos = None
    fleet_pos = None
    for i, release in enumerate(releases):
        if release['version'] == api_version:
            api_pos = i
        if release['version'] == fleet_latest:
            fleet_pos = i

    if api_pos is not None and fleet_pos is not None:
        return fleet_pos - api_pos

    return None


def get_release_date_for_version(version):
    """Get release date for a version from API or fallback."""
    releases = fetch_ios_releases()
    if releases:
        for release in releases:
            if release['version'] == version:
                return release['release_date']

    # Fall back to static dictionary
    return IOS_RELEASE_DATES_FALLBACK.get(version)


def get_os_version_stats():
    """Get OS version statistics for the fleet with live release data.

    Returns:
        dict with:
        - versions: list of version stats (version, count, percentage, days_old, is_latest, support_status)
        - total_devices: total device count
        - latest_version: the newest version in the fleet
        - devices_on_latest: count of devices on latest in fleet
        - devices_needing_update: count of devices not on fleet latest
        - latest_available: latest iOS version from Apple (from API)
        - support_info: support/EOL info for major versions
        - versions_behind: how many versions the fleet is behind
    """
    devices = get_all_devices_with_os()
    if not devices:
        return {'versions': [], 'total_devices': 0}

    # Filter to only our trolley devices
    trolley_serials = set(TROLLEY_DATA.keys())
    fleet_devices = [d for d in devices if d['serial_number'] in trolley_serials]

    # Fetch latest available from API (non-blocking, uses cache)
    latest_available = get_latest_ios_version()
    support_info = fetch_ios_support_info()

    # Count by version
    version_counts = {}
    for device in fleet_devices:
        version = device.get('os_version', 'Unknown')
        if version not in version_counts:
            version_counts[version] = {
                'count': 0,
                'devices': []
            }
        version_counts[version]['count'] += 1
        version_counts[version]['devices'].append({
            'serial': device['serial_number'],
            'name': device.get('name'),
            'label': TROLLEY_DATA.get(device['serial_number'], {}).get('label', 'Unknown')
        })

    # Sort versions (newest first)
    def version_key(v):
        try:
            parts = v.split('.')
            return tuple(int(p) for p in parts)
        except (ValueError, AttributeError):
            return (0, 0, 0)

    sorted_versions = sorted(version_counts.keys(), key=version_key, reverse=True)

    # Determine latest version in fleet
    latest_version = sorted_versions[0] if sorted_versions else 'Unknown'

    # Calculate days since release for each version
    today = datetime.now().date()
    version_stats = []
    for version in sorted_versions:
        count = version_counts[version]['count']
        percentage = round(count / len(fleet_devices) * 100, 1) if fleet_devices else 0

        # Get release date from API or fallback
        release_date = get_release_date_for_version(version)
        if release_date:
            release_dt = datetime.strptime(release_date, '%Y-%m-%d').date()
            days_old = (today - release_dt).days
        else:
            days_old = None  # Unknown release date

        # Get support status for this version's major version
        major_version = version.split('.')[0] if version else None
        version_support = None
        if support_info and major_version:
            version_support = support_info.get(major_version)

        version_stats.append({
            'version': version,
            'count': count,
            'percentage': percentage,
            'days_old': days_old,
            'is_latest': version == latest_version,
            'devices': version_counts[version]['devices'],
            'support_status': version_support
        })

    # Count devices needing update (based on fleet latest)
    devices_on_latest = version_counts.get(latest_version, {}).get('count', 0)
    devices_needing_update = len(fleet_devices) - devices_on_latest

    # Calculate versions behind from Apple's latest
    versions_behind = calculate_versions_behind(latest_version, latest_available)

    return {
        'versions': version_stats,
        'total_devices': len(fleet_devices),
        'latest_version': latest_version,
        'devices_on_latest': devices_on_latest,
        'devices_needing_update': devices_needing_update,
        'latest_available': latest_available,
        'support_info': support_info,
        'versions_behind': versions_behind
    }


def get_usage_stats(hours=24):
    """Get usage statistics for the last N hours."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    cutoff = datetime.now() - timedelta(hours=hours)
    cutoff_str = cutoff.strftime('%Y-%m-%d %H:%M:%S')

    # Get completed sessions in the time period
    c.execute('''
        SELECT serial_number, start_time, end_time, start_battery, end_battery
        FROM usage_sessions
        WHERE is_active = 0 AND start_time >= ?
        ORDER BY serial_number, start_time
    ''', (cutoff_str,))

    sessions = c.fetchall()
    conn.close()

    # Aggregate by device
    device_stats = {}
    for serial, start, end, start_bat, end_bat in sessions:
        if serial not in device_stats:
            device_stats[serial] = {
                'sessions': 0,
                'total_minutes': 0,
                'battery_used': 0,
                'trolley_info': TROLLEY_DATA.get(serial, {})
            }

        # Calculate duration
        try:
            start_dt = datetime.strptime(start, '%Y-%m-%d %H:%M:%S')
            end_dt = datetime.strptime(end, '%Y-%m-%d %H:%M:%S')
            duration = (end_dt - start_dt).total_seconds() / 60

            device_stats[serial]['sessions'] += 1
            device_stats[serial]['total_minutes'] += duration
            if start_bat and end_bat:
                device_stats[serial]['battery_used'] += (start_bat - end_bat)
        except:
            pass

    return device_stats


def get_fleet_stats():
    """Get current fleet statistics from JAMF."""
    try:
        data = jamf_api_get('api/v2/mobile-devices')
        devices = data.get('results', [])
        tracked_serials = set(TROLLEY_DATA.keys())
        tracked_devices = [d for d in devices if d.get('serialNumber') in tracked_serials]
        return {
            'total': len(tracked_devices),
            'devices': tracked_devices
        }
    except Exception as e:
        print(f"[ERROR] Failed to get fleet stats: {e}")
        return {'total': 75, 'devices': []}


def get_problem_devices():
    """Identify devices with issues."""
    problems = {
        'low_battery': [],
        'offline': [],
        'missing_apps': []
    }

    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        # Get latest battery reading for each device
        c.execute('''
            SELECT serial_number, battery_level, MAX(timestamp)
            FROM battery_readings
            WHERE timestamp >= datetime('now', '-2 hours')
            GROUP BY serial_number
        ''')

        for serial, battery, _ in c.fetchall():
            if battery is not None and battery < 20:
                trolley_info = TROLLEY_DATA.get(serial, {})
                problems['low_battery'].append({
                    'serial': serial,
                    'battery': battery,
                    'label': trolley_info.get('label', serial),
                    'trolley': trolley_info.get('trolley', 'Unknown')
                })

        conn.close()
    except Exception as e:
        print(f"[ERROR] get_problem_devices: {e}")

    return problems


def get_devices_not_charging():
    """Identify devices that should be charging but aren't."""
    not_charging = []

    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        # Get devices with 2+ readings in last hour to detect charging trend
        c.execute('''
            SELECT serial_number,
                   GROUP_CONCAT(battery_level) as levels,
                   GROUP_CONCAT(timestamp) as times,
                   COUNT(*) as reading_count
            FROM battery_readings
            WHERE timestamp >= datetime('now', '-1 hour')
            GROUP BY serial_number
            HAVING reading_count >= 2
        ''')

        for serial, levels_str, times_str, count in c.fetchall():
            levels = [int(l) for l in levels_str.split(',')]
            latest_battery = levels[-1]
            earliest_battery = levels[0]

            # Device is not charging if:
            # - Battery < 80% (should be charging)
            # - Battery hasn't increased (or decreased) in last hour
            if latest_battery < 80 and latest_battery <= earliest_battery:
                trolley_info = TROLLEY_DATA.get(serial, {})
                not_charging.append({
                    'serial': serial,
                    'battery': latest_battery,
                    'trend': latest_battery - earliest_battery,
                    'label': trolley_info.get('label', serial),
                    'trolley': trolley_info.get('trolley', 'Unknown')
                })

        # Also flag low battery devices with only 1 recent reading
        c.execute('''
            SELECT br.serial_number, br.battery_level
            FROM battery_readings br
            INNER JOIN (
                SELECT serial_number, MAX(timestamp) as max_ts
                FROM battery_readings
                WHERE timestamp >= datetime('now', '-1 hour')
                GROUP BY serial_number
                HAVING COUNT(*) = 1
            ) latest ON br.serial_number = latest.serial_number AND br.timestamp = latest.max_ts
            WHERE br.battery_level < 50
        ''')

        for serial, battery in c.fetchall():
            if not any(d['serial'] == serial for d in not_charging):
                trolley_info = TROLLEY_DATA.get(serial, {})
                not_charging.append({
                    'serial': serial,
                    'battery': battery,
                    'trend': 0,
                    'label': trolley_info.get('label', serial),
                    'trolley': trolley_info.get('trolley', 'Unknown')
                })

        conn.close()
    except Exception as e:
        print(f"[ERROR] get_devices_not_charging: {e}")

    # Sort by battery level (lowest first)
    not_charging.sort(key=lambda x: x['battery'])
    return not_charging


def get_devices_needing_attention():
    """Get devices that need immediate attention - used but not returned to charger."""
    needs_attention = []

    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        today = datetime.now().strftime('%Y-%m-%d')

        # Find devices that had usage sessions today but battery is still low
        c.execute('''
            SELECT DISTINCT us.serial_number
            FROM usage_sessions us
            WHERE DATE(us.start_time) = ?
        ''', (today,))

        used_today = [row[0] for row in c.fetchall()]

        # Get current battery for devices used today
        for serial in used_today:
            c.execute('''
                SELECT battery_level FROM battery_readings
                WHERE serial_number = ?
                ORDER BY timestamp DESC LIMIT 1
            ''', (serial,))
            row = c.fetchone()
            if row and row[0] < 50:
                trolley_info = TROLLEY_DATA.get(serial, {})
                needs_attention.append({
                    'serial': serial,
                    'battery': row[0],
                    'label': trolley_info.get('label', serial),
                    'trolley': trolley_info.get('trolley', 'Unknown'),
                    'reason': 'Used today, low battery'
                })

        conn.close()
    except Exception as e:
        print(f"[ERROR] get_devices_needing_attention: {e}")

    needs_attention.sort(key=lambda x: x['battery'])
    return needs_attention


def get_week_usage_breakdown():
    """Get day-by-day usage breakdown for current week and comparison with last week."""
    today = datetime.now()

    # Find Monday of current week
    days_since_monday = today.weekday()
    monday = today - timedelta(days=days_since_monday)
    last_monday = monday - timedelta(days=7)

    week_data = {
        'this_week': {},
        'last_week': {},
        'days': ['Mon', 'Tue', 'Wed', 'Thu', 'Fri']
    }

    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        # Get this week's data day by day
        for i in range(5):  # Mon-Fri
            day_date = (monday + timedelta(days=i)).strftime('%Y-%m-%d')
            c.execute('''
                SELECT COALESCE(SUM(total_usage_minutes), 0), COUNT(DISTINCT serial_number)
                FROM device_daily_stats WHERE date = ?
            ''', (day_date,))
            row = c.fetchone()
            week_data['this_week'][i] = {
                'date': day_date,
                'minutes': row[0] or 0,
                'devices': row[1] or 0
            }

            # Get last week's same day
            last_day_date = (last_monday + timedelta(days=i)).strftime('%Y-%m-%d')
            c.execute('''
                SELECT COALESCE(SUM(total_usage_minutes), 0), COUNT(DISTINCT serial_number)
                FROM device_daily_stats WHERE date = ?
            ''', (last_day_date,))
            row = c.fetchone()
            week_data['last_week'][i] = {
                'date': last_day_date,
                'minutes': row[0] or 0,
                'devices': row[1] or 0
            }

        conn.close()
    except Exception as e:
        print(f"[ERROR] get_week_usage_breakdown: {e}")

    return week_data


def get_today_usage_summary():
    """Get detailed usage summary for today."""
    today = datetime.now().strftime('%Y-%m-%d')
    yesterday = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')

    from devices import get_trolley_names
    summary = {
        'total_devices_used': 0,
        'total_minutes': 0,
        'by_trolley': {t: {'devices': 0, 'minutes': 0} for t in get_trolley_names()},
        'yesterday': {'devices': 0, 'minutes': 0},
        'vs_yesterday': {'devices': 0, 'minutes': 0}
    }

    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        # Today's totals
        c.execute('''
            SELECT serial_number, total_usage_minutes
            FROM device_daily_stats WHERE date = ?
        ''', (today,))

        for serial, minutes in c.fetchall():
            summary['total_devices_used'] += 1
            summary['total_minutes'] += minutes
            trolley = TROLLEY_DATA.get(serial, {}).get('trolley', 'Unknown')
            if trolley in summary['by_trolley']:
                summary['by_trolley'][trolley]['devices'] += 1
                summary['by_trolley'][trolley]['minutes'] += minutes

        # Yesterday's totals for comparison
        c.execute('''
            SELECT COUNT(DISTINCT serial_number), COALESCE(SUM(total_usage_minutes), 0)
            FROM device_daily_stats WHERE date = ?
        ''', (yesterday,))
        row = c.fetchone()
        summary['yesterday']['devices'] = row[0] or 0
        summary['yesterday']['minutes'] = row[1] or 0

        # Calculate difference
        summary['vs_yesterday']['devices'] = summary['total_devices_used'] - summary['yesterday']['devices']
        summary['vs_yesterday']['minutes'] = summary['total_minutes'] - summary['yesterday']['minutes']

        conn.close()
    except Exception as e:
        print(f"[ERROR] get_today_usage_summary: {e}")

    return summary


def is_school_day(date_obj=None):
    """Check if a date is a school day (Mon-Fri, not holidays)."""
    if date_obj is None:
        date_obj = datetime.now()
    # Weekday: 0=Mon, 6=Sun
    if date_obj.weekday() >= 5:
        return False
    # TODO: Add holiday calendar check
    return True


def calculate_readiness_percentage(trolley_devices, battery_threshold=30):
    """Calculate percentage of devices that are ready (battery >= threshold)."""
    if not trolley_devices:
        return 0
    ready = sum(1 for d in trolley_devices if d.get('battery', 0) >= battery_threshold)
    return (ready / len(trolley_devices)) * 100
