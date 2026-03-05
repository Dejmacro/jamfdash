"""
JAMF API client module for JAMF Dashboard.
Handles OAuth token management and API requests.
"""

import json
import time
import urllib.request
import urllib.parse

from config import JAMF_URL, CLIENT_ID, CLIENT_SECRET

# Token cache
_token_cache = {
    'access_token': None,
    'expires_at': 0
}


def get_token():
    """Get a valid access token, refreshing if needed."""
    now = time.time()

    # Return cached token if still valid (with 60s buffer)
    if _token_cache['access_token'] and _token_cache['expires_at'] > now + 60:
        return _token_cache['access_token']

    if not CLIENT_ID or not CLIENT_SECRET:
        raise ValueError("JAMF_CLIENT_ID and JAMF_CLIENT_SECRET environment variables must be set")

    # Request new token
    url = f"{JAMF_URL}/api/oauth/token"
    data = urllib.parse.urlencode({
        'client_id': CLIENT_ID,
        'client_secret': CLIENT_SECRET,
        'grant_type': 'client_credentials'
    }).encode('utf-8')

    req = urllib.request.Request(url, data=data)
    req.add_header('Content-Type', 'application/x-www-form-urlencoded')

    with urllib.request.urlopen(req) as response:
        token_data = json.loads(response.read().decode('utf-8'))

    _token_cache['access_token'] = token_data['access_token']
    # Token typically lasts 30 minutes
    _token_cache['expires_at'] = now + token_data.get('expires_in', 1800)

    return _token_cache['access_token']


def jamf_api_get(path):
    """Make authenticated GET request to JAMF API."""
    token = get_token()
    url = f"{JAMF_URL}/{path}"
    req = urllib.request.Request(url)
    req.add_header('Authorization', f'Bearer {token}')
    req.add_header('Accept', 'application/json')

    try:
        with urllib.request.urlopen(req) as response:
            return json.loads(response.read().decode('utf-8'))
    except Exception as e:
        print(f"[JAMF API] Error: {e}")
        return {}


# Command type mapping: Classic API name -> Jamf Pro API v2 name
# Valid v2 command types (from JAMF API error response):
# CLEAR_PASSCODE, DEVICE_LOCK, DISABLE_LOST_MODE, ENABLE_LOST_MODE,
# ERASE_DEVICE, RESTART_DEVICE, SHUT_DOWN_DEVICE, DEVICE_INFORMATION,
# SETTINGS, REFRESH_CELLULAR_PLANS, PLAY_LOST_MODE_SOUND
COMMAND_TYPE_MAP = {
    'RestartDevice': 'RESTART_DEVICE',
    'EraseDevice': 'ERASE_DEVICE',
    'DeviceWipe': 'ERASE_DEVICE',
    'DeviceLock': 'DEVICE_LOCK',
    'ClearPasscode': 'CLEAR_PASSCODE',
    'EnableLostMode': 'ENABLE_LOST_MODE',
    'DisableLostMode': 'DISABLE_LOST_MODE',
    'PlayLostModeSound': 'PLAY_LOST_MODE_SOUND',
    'ShutDownDevice': 'SHUT_DOWN_DEVICE',
    'DeviceInformation': 'DEVICE_INFORMATION',
    'RefreshCellularPlans': 'REFRESH_CELLULAR_PLANS',
    'SetTimeZone': 'SETTINGS',  # Uses SETTINGS with timeZone parameter
}

# Commands that require additional parameters (not just commandType)
SETTINGS_COMMANDS = {
    'SetTimeZone',  # Requires timeZone parameter
}

# Commands that use Classic API instead of v2
# ScheduleOSUpdate: install_action 1=download only, 2=download+install
CLASSIC_API_COMMANDS = {
    'ScheduleOSUpdate',
    'BlankPush',
    'Wallpaper',  # Requires wallpaper_setting and image
}

# Default timezone for school (Kingaroy is in Queensland, Australia)
DEFAULT_TIMEZONE = 'Australia/Brisbane'


def get_all_devices_with_os(force_refresh=False):
    """Get all mobile devices with their OS version info.

    Uses database cache ONLY - never auto-refreshes on page load.
    Cache is populated by:
    - Scheduler (every 15 min during school hours)
    - Manual Sync button click

    Returns:
        list of dicts with device_id, serial, os_version, etc.
    """
    from devices import TROLLEY_DATA

    trolley_serials = set(TROLLEY_DATA.keys())

    if force_refresh:
        # Only refresh when explicitly requested (Sync button)
        print("[JAMF API] Force refreshing device info cache from JAMF...")
        refresh_device_info_cache(trolley_serials)

    # Always return cached data (may be empty if scheduler hasn't run yet)
    return get_cached_device_info(trolley_serials)


def get_cached_device_info(trolley_serials):
    """Get device info from the database cache."""
    from database import db_lock, get_db

    with db_lock:
        conn = get_db()
        conn.row_factory = lambda c, r: dict(zip([col[0] for col in c.description], r))
        cursor = conn.cursor()
        cursor.execute('''
            SELECT device_id as id, serial_number, name, os_version, battery_level,
                   last_inventory_update, model, updated_at
            FROM device_info_cache
            WHERE serial_number IN ({})
        '''.format(','.join('?' * len(trolley_serials))), tuple(trolley_serials))
        rows = cursor.fetchall()
        conn.close()
        return rows


def refresh_device_info_cache(trolley_serials=None):
    """Refresh the device info cache from JAMF API.

    Fetches detailed info for fleet devices and stores in database.
    Uses rate limiting to avoid JAMF API throttling.
    """
    import time
    from devices import TROLLEY_DATA
    from database import db_lock, get_db
    from datetime import datetime

    if trolley_serials is None:
        trolley_serials = set(TROLLEY_DATA.keys())

    # Get basic device list
    data = jamf_api_get('JSSResource/mobiledevices')
    if not data:
        print("[JAMF API] Failed to fetch device list")
        return 0

    devices = data.get('mobile_devices', [])
    fleet_devices = [d for d in devices if d.get('serial_number') in trolley_serials]

    print(f"[JAMF API] Fetching details for {len(fleet_devices)} fleet devices (with rate limiting)...")
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    updated_count = 0
    error_count = 0

    for i, device in enumerate(fleet_devices):
        device_id = device.get('id')
        serial = device.get('serial_number')

        try:
            detail = jamf_api_get(f'JSSResource/mobiledevices/id/{device_id}')
            if detail:
                general = detail.get('mobile_device', {}).get('general', {})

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
                        general.get('os_version', 'Unknown'),
                        general.get('battery_level'),
                        general.get('last_inventory_update_utc') or general.get('last_inventory_update'),
                        general.get('model'),
                        now
                    ))
                    conn.commit()
                    conn.close()
                updated_count += 1

            # Rate limit: 200ms delay between requests to avoid throttling
            if i < len(fleet_devices) - 1:
                time.sleep(0.2)

        except Exception as e:
            error_count += 1
            print(f"[JAMF API] Error fetching detail for device {device_id}: {e}")
            # On error, wait longer before retrying
            time.sleep(1)

        # Progress log every 25 devices
        if (i + 1) % 25 == 0:
            print(f"[JAMF API] Progress: {i + 1}/{len(fleet_devices)} devices cached")

    print(f"[JAMF API] Cache refresh complete: {updated_count} updated, {error_count} errors")
    return updated_count


def get_device_os_details(device_id):
    """Get detailed OS info for a specific device.

    Returns:
        dict with os_version, os_build, available updates
    """
    data = jamf_api_get(f'JSSResource/mobiledevices/id/{device_id}')
    if not data:
        return None

    general = data.get('mobile_device', {}).get('general', {})
    return {
        'os_version': general.get('os_version'),
        'os_build': general.get('os_build'),
        'device_name': general.get('device_name'),
        'serial_number': general.get('serial_number')
    }


def get_device_management_id(device_id):
    """Get the managementId (UUID) for a device from its numeric ID."""
    token = get_token()
    # Use the v2 mobile-devices endpoint to get managementId
    url = f"{JAMF_URL}/api/v2/mobile-devices/{device_id}"
    req = urllib.request.Request(url)
    req.add_header('Authorization', f'Bearer {token}')
    req.add_header('Accept', 'application/json')

    try:
        with urllib.request.urlopen(req) as response:
            data = json.loads(response.read().decode('utf-8'))
            return data.get('managementId')
    except urllib.error.HTTPError as e:
        print(f"[JAMF API] Failed to get managementId for device {device_id}: {e.code}")
        return None
    except Exception as e:
        print(f"[JAMF API] Error getting managementId: {e}")
        return None


def send_mdm_command(device_id, command, **kwargs):
    """Send MDM command using Jamf Pro API v2 or Classic API as appropriate.

    Args:
        device_id: Numeric device ID
        command: Command name (e.g., 'RestartDevice', 'SetTimeZone')
        **kwargs: Additional parameters for specific commands:
            - timezone: For SetTimeZone command (default: Australia/Brisbane)
            - wallpaper_setting: For Wallpaper (1=lock, 2=home, 3=both)
            - wallpaper_content: For Wallpaper (base64 encoded image)
    """
    from datetime import datetime
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    # ScheduleOSUpdate uses the modern Managed Software Updates API
    if command == 'ScheduleOSUpdate':
        return send_managed_software_update([device_id], 'DOWNLOAD_INSTALL', 'LATEST_ANY')

    # Classic API commands (BlankPush, Wallpaper)
    if command in CLASSIC_API_COMMANDS:
        print(f"[{ts}] [JAMF-CMD] Routing {command} to Classic API for device {device_id}")
        return send_classic_api_command([device_id], command, **kwargs)

    # Map classic command name to new API command type
    command_type = COMMAND_TYPE_MAP.get(command)
    if not command_type:
        return {'success': False, 'error': f'Unknown command: {command}'}

    # Get the device's managementId
    management_id = get_device_management_id(device_id)
    if not management_id:
        print(f"[{ts}] [JAMF-CMD] ERROR: Could not get managementId for device {device_id}")
        return {'success': False, 'error': f'Could not get managementId for device {device_id}'}

    print(f"[{ts}] [JAMF-CMD] Sending {command_type} to device {device_id} (managementId: {management_id})")

    # Build the command payload for Jamf Pro API v2
    command_data = {"commandType": command_type}

    # Handle SETTINGS commands with additional parameters
    if command in SETTINGS_COMMANDS:
        if command == 'SetTimeZone':
            timezone = kwargs.get('timezone', DEFAULT_TIMEZONE)
            command_data["timeZone"] = timezone
            print(f"[{ts}] [JAMF-CMD] Setting timezone to: {timezone}")

    payload = {
        "clientData": [
            {
                "managementId": management_id
            }
        ],
        "commandData": command_data
    }

    token = get_token()
    url = f"{JAMF_URL}/api/v2/mdm/commands"

    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), method='POST')
        req.add_header('Authorization', f'Bearer {token}')
        req.add_header('Content-Type', 'application/json')
        req.add_header('Accept', 'application/json')

        with urllib.request.urlopen(req) as response:
            result = json.loads(response.read().decode('utf-8'))
            print(f"[{ts}] [JAMF-CMD] Success: {result}")
            return {'success': True, 'result': result}
    except urllib.error.HTTPError as e:
        error_body = e.read().decode('utf-8')
        print(f"[{ts}] [JAMF-CMD] Error {e.code}: {error_body}")
        return {'success': False, 'error': f'JAMF API error {e.code}', 'details': error_body}
    except Exception as e:
        print(f"[{ts}] [JAMF-CMD] Exception: {e}")
        return {'success': False, 'error': str(e)}


def send_managed_software_update(device_ids, update_action='DOWNLOAD_INSTALL', version_type='LATEST_ANY'):
    """Send iOS software update using the modern Managed Software Updates API.

    This is the recommended approach for 2026+ using Declarative Device Management.

    Args:
        device_ids: List of numeric device IDs
        update_action: 'DOWNLOAD_ONLY', 'DOWNLOAD_INSTALL', 'DOWNLOAD_INSTALL_ALLOW_DEFERRAL', etc.
        version_type: 'LATEST_ANY', 'LATEST_MAJOR_VERSION', 'LATEST_MINOR_VERSION', or specific version

    Returns:
        dict with success status and plan details
    """
    from datetime import datetime
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    print(f"[{ts}] [MANAGED-UPDATE] Creating software update plan for {len(device_ids)} devices", flush=True)
    print(f"[{ts}] [MANAGED-UPDATE] Action: {update_action}, Version: {version_type}", flush=True)

    # Build the payload for managed software updates API
    devices = [{"objectType": "MOBILE_DEVICE", "deviceId": str(did)} for did in device_ids]

    payload = {
        "devices": devices,
        "config": {
            "updateAction": update_action,
            "versionType": version_type
        }
    }

    print(f"[{ts}] [MANAGED-UPDATE] Payload: {json.dumps(payload)}", flush=True)

    token = get_token()
    url = f"{JAMF_URL}/api/v1/managed-software-updates/plans"

    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), method='POST')
        req.add_header('Authorization', f'Bearer {token}')
        req.add_header('Content-Type', 'application/json')
        req.add_header('Accept', 'application/json')

        with urllib.request.urlopen(req) as response:
            result = json.loads(response.read().decode('utf-8'))
            print(f"[{ts}] [MANAGED-UPDATE] Success: Plan created")
            return {
                'success': True,
                'commands_sent': len(device_ids),
                'plan': result
            }
    except urllib.error.HTTPError as e:
        error_body = e.read().decode('utf-8')
        print(f"[{ts}] [MANAGED-UPDATE] Error {e.code}: {error_body}", flush=True)
        return {'success': False, 'error': f'JAMF API error {e.code}', 'details': error_body}
    except Exception as e:
        print(f"[{ts}] [MANAGED-UPDATE] Exception: {e}")
        return {'success': False, 'error': str(e)}


def send_classic_api_command(device_ids, command, **kwargs):
    """Send MDM command using Classic API for commands not supported by v2.

    Used for: BlankPush, Wallpaper

    Args:
        device_ids: List of numeric device IDs
        command: Command name (e.g., 'BlankPush', 'Wallpaper')
        **kwargs: Additional parameters:
            - wallpaper_setting: 1=lock screen, 2=home screen, 3=both (default: 3)
            - wallpaper_content: base64 encoded image data

    Returns:
        dict with success status
    """
    from datetime import datetime
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    # ScheduleOSUpdate now uses modern Managed Software Updates API
    if command == 'ScheduleOSUpdate':
        return send_managed_software_update(device_ids, 'DOWNLOAD_INSTALL', 'LATEST_ANY')

    if command not in CLASSIC_API_COMMANDS:
        return {'success': False, 'error': f'Command {command} not supported by Classic API'}

    token = get_token()

    # Handle Wallpaper command (requires XML payload)
    if command == 'Wallpaper':
        wallpaper_setting = kwargs.get('wallpaper_setting', 3)  # Default: both screens
        wallpaper_content = kwargs.get('wallpaper_content')

        if not wallpaper_content:
            return {'success': False, 'error': 'Wallpaper command requires wallpaper_content (base64 image)'}

        # Build XML payload for wallpaper command
        device_xml = ''.join(f'<mobile_device><id>{did}</id></mobile_device>' for did in device_ids)
        xml_payload = f'''<?xml version="1.0" encoding="UTF-8"?>
<mobile_device_command>
    <general>
        <command>Wallpaper</command>
        <wallpaper_setting>{wallpaper_setting}</wallpaper_setting>
        <wallpaper_content>{wallpaper_content}</wallpaper_content>
    </general>
    <mobile_devices>{device_xml}</mobile_devices>
</mobile_device_command>'''

        url = f"{JAMF_URL}/JSSResource/mobiledevicecommands/command/Wallpaper"
        print(f"[{ts}] [CLASSIC-CMD] Sending Wallpaper to {len(device_ids)} devices")

        try:
            req = urllib.request.Request(url, data=xml_payload.encode('utf-8'), method='POST')
            req.add_header('Authorization', f'Bearer {token}')
            req.add_header('Content-Type', 'application/xml')
            req.add_header('Accept', 'application/json')

            with urllib.request.urlopen(req) as response:
                result = response.read().decode('utf-8')
                print(f"[{ts}] [CLASSIC-CMD] Wallpaper success")
                return {'success': True, 'commands_sent': len(device_ids), 'result': result}
        except urllib.error.HTTPError as e:
            error_body = e.read().decode('utf-8')
            print(f"[{ts}] [CLASSIC-CMD] Wallpaper error {e.code}: {error_body}")
            return {'success': False, 'error': f'JAMF API error {e.code}', 'details': error_body}
        except Exception as e:
            print(f"[{ts}] [CLASSIC-CMD] Wallpaper exception: {e}")
            return {'success': False, 'error': str(e)}

    # Build device ID list for URL (for simple commands like BlankPush)
    id_list = ','.join(str(id) for id in device_ids)

    # Build URL based on command
    if command == 'BlankPush':
        url = f"{JAMF_URL}/JSSResource/mobiledevicecommands/command/BlankPush/id/{id_list}"
    else:
        return {'success': False, 'error': f'Unknown Classic API command: {command}'}

    print(f"[{ts}] [CLASSIC-CMD] Sending {command} to {len(device_ids)} devices")
    print(f"[{ts}] [CLASSIC-CMD] URL: {url}")

    try:
        # POST with empty body - Classic API requires data parameter for POST
        req = urllib.request.Request(url, data=b'', method='POST')
        req.add_header('Authorization', f'Bearer {token}')
        req.add_header('Accept', 'application/json')

        with urllib.request.urlopen(req) as response:
            result = response.read().decode('utf-8')
            print(f"[{ts}] [CLASSIC-CMD] Success: {result[:200]}")
            return {'success': True, 'commands_sent': len(device_ids), 'result': result}
    except urllib.error.HTTPError as e:
        error_body = e.read().decode('utf-8')
        print(f"[{ts}] [CLASSIC-CMD] Error {e.code}: {error_body}")
        return {'success': False, 'error': f'JAMF API error {e.code}', 'details': error_body}
    except Exception as e:
        print(f"[{ts}] [CLASSIC-CMD] Exception: {e}")
        return {'success': False, 'error': str(e)}


def get_device_last_contact(device_id):
    """Get the last contact time for a device from JAMF API."""
    token = get_token()
    url = f"{JAMF_URL}/api/v2/mobile-devices/{device_id}"
    req = urllib.request.Request(url)
    req.add_header('Authorization', f'Bearer {token}')
    req.add_header('Accept', 'application/json')

    try:
        with urllib.request.urlopen(req) as response:
            data = json.loads(response.read().decode('utf-8'))
            # Return lastInventoryUpdateTimestamp which updates after device contacts JAMF
            return data.get('lastInventoryUpdateTimestamp') or data.get('lastContactTime')
    except Exception as e:
        print(f"[JAMF API] Error getting last contact for device {device_id}: {e}")
        return None


def get_device_management_history(device_id):
    """Get management history for a device from JAMF Classic API.

    This includes command history with status (Pending, Completed, Failed).

    Args:
        device_id: Numeric device ID

    Returns:
        dict with management_commands list, or None on error
    """
    token = get_token()
    url = f"{JAMF_URL}/JSSResource/mobiledevicehistory/id/{device_id}"
    req = urllib.request.Request(url)
    req.add_header('Authorization', f'Bearer {token}')
    req.add_header('Accept', 'application/json')

    try:
        with urllib.request.urlopen(req) as response:
            data = json.loads(response.read().decode('utf-8'))
            history = data.get('mobile_device_history', {})
            return {
                'management_commands': history.get('management_commands', {}),
                'audits': history.get('audits', [])
            }
    except urllib.error.HTTPError as e:
        print(f"[JAMF API] Error getting management history for device {device_id}: {e.code}")
        return None
    except Exception as e:
        print(f"[JAMF API] Error getting management history: {e}")
        return None


def parse_relative_time(time_str):
    """Parse JAMF's relative time strings like 'About a minute ago', '2 minutes ago'.

    Returns datetime or None if can't parse.
    """
    from datetime import datetime, timedelta
    import re

    if not time_str or not isinstance(time_str, str):
        return None

    time_str = time_str.lower().strip()
    now = datetime.now()

    # Handle "just now" or "moments ago"
    if 'just now' in time_str or 'moments ago' in time_str:
        return now - timedelta(seconds=30)

    # Handle "about a minute ago"
    if 'about a minute ago' in time_str:
        return now - timedelta(minutes=1)

    # Handle "X minutes ago"
    match = re.search(r'(\d+)\s*minutes?\s*ago', time_str)
    if match:
        minutes = int(match.group(1))
        return now - timedelta(minutes=minutes)

    # Handle "about an hour ago"
    if 'about an hour ago' in time_str:
        return now - timedelta(hours=1)

    # Handle "X hours ago"
    match = re.search(r'(\d+)\s*hours?\s*ago', time_str)
    if match:
        hours = int(match.group(1))
        return now - timedelta(hours=hours)

    # Handle "yesterday"
    if 'yesterday' in time_str:
        return now - timedelta(days=1)

    # Handle "X days ago"
    match = re.search(r'(\d+)\s*days?\s*ago', time_str)
    if match:
        days = int(match.group(1))
        return now - timedelta(days=days)

    return None


def parse_jamf_command_time(cmd_time):
    """Parse a JAMF command timestamp which may be epoch, ISO, or relative.

    Returns datetime or None.
    """
    from datetime import datetime

    if not cmd_time:
        return None

    # If it's epoch milliseconds (integer)
    if isinstance(cmd_time, int):
        return datetime.fromtimestamp(cmd_time / 1000)

    # If it's a string
    if isinstance(cmd_time, str):
        # Try ISO format first
        try:
            return datetime.fromisoformat(cmd_time.replace('Z', '+00:00')).replace(tzinfo=None)
        except ValueError:
            pass

        # Try standard datetime format
        try:
            return datetime.strptime(cmd_time, '%Y-%m-%d %H:%M:%S')
        except ValueError:
            pass

        # Try relative time parsing
        relative_dt = parse_relative_time(cmd_time)
        if relative_dt:
            return relative_dt

    return None


def get_command_status_from_history(device_id, command_type, since_timestamp):
    """Check if a specific command was completed for a device.

    Args:
        device_id: Numeric device ID
        command_type: The command type (e.g., 'RestartDevice')
        since_timestamp: Only consider commands after this timestamp (ISO format or datetime)

    Returns:
        dict with 'status' ('completed', 'pending', 'failed', 'not_found')
        and 'completed_at' if available
    """
    from datetime import datetime

    history = get_device_management_history(device_id)
    if not history:
        return {'status': 'unknown', 'error': 'Could not fetch history'}

    mgmt_cmds = history.get('management_commands', {})

    # Map our command names to what JAMF shows in history
    history_command_map = {
        'RestartDevice': 'RestartDevice',
        'ShutDownDevice': 'ShutDownDevice',
        'DeviceLock': 'DeviceLock',
        'BlankPush': 'BlankPush',
        'RenewMDMProfile': 'RenewMdmProfile',
        'ClearPasscode': 'ClearPasscode',
        'EnableLostMode': 'EnableLostMode',
        'DisableLostMode': 'DisableLostMode',
        'EraseDevice': 'EraseDevice',
    }

    target_cmd = history_command_map.get(command_type, command_type)

    # Parse since_timestamp
    if isinstance(since_timestamp, str):
        try:
            since_dt = datetime.fromisoformat(since_timestamp.replace('Z', '+00:00')).replace(tzinfo=None)
        except ValueError:
            try:
                since_dt = datetime.strptime(since_timestamp, '%Y-%m-%d %H:%M:%S')
            except ValueError:
                # Can't parse since_timestamp, return not_found to fall back to other methods
                return {'status': 'not_found', 'error': f'Could not parse since_timestamp: {since_timestamp}'}
    else:
        since_dt = since_timestamp.replace(tzinfo=None) if hasattr(since_timestamp, 'replace') else since_timestamp

    # Check completed commands
    completed = mgmt_cmds.get('completed', [])
    for cmd in completed:
        if cmd.get('name') == target_cmd or cmd.get('command') == target_cmd:
            # Parse the command timestamp (handles epoch, ISO, and relative times)
            cmd_time_raw = cmd.get('date_time_completed') or cmd.get('completed_epoch')
            cmd_dt = parse_jamf_command_time(cmd_time_raw)

            if cmd_dt:
                # Compare timestamps (both should be naive datetime now)
                if cmd_dt > since_dt:
                    return {
                        'status': 'completed',
                        'completed_at': str(cmd_time_raw)
                    }

    # Check pending commands
    pending = mgmt_cmds.get('pending', [])
    for cmd in pending:
        if cmd.get('name') == target_cmd or cmd.get('command') == target_cmd:
            return {'status': 'pending'}

    # Check failed commands
    failed = mgmt_cmds.get('failed', [])
    for cmd in failed:
        if cmd.get('name') == target_cmd or cmd.get('command') == target_cmd:
            cmd_time = cmd.get('date_time_failed')
            if cmd_time:
                return {
                    'status': 'failed',
                    'failed_at': str(cmd_time),
                    'error': cmd.get('error', 'Command failed')
                }

    return {'status': 'not_found'}


def send_bulk_mdm_command(device_ids, command, **kwargs):
    """Send MDM command to multiple devices using Jamf Pro API v2.

    The v2 API supports multiple managementIds in a single request.

    Args:
        device_ids: List of numeric device IDs
        command: Command name (e.g., 'RestartDevice', 'SetTimeZone')
        **kwargs: Additional parameters for specific commands:
            - timezone: For SetTimeZone command (default: Australia/Brisbane)

    Returns:
        dict with success status and per-device results
    """
    from datetime import datetime
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    # Map command name to API command type
    command_type = COMMAND_TYPE_MAP.get(command)
    if not command_type:
        return {'success': False, 'error': f'Unknown command: {command}'}

    print(f"[{ts}] [BULK-CMD] Sending {command_type} to {len(device_ids)} devices")

    # Get managementIds for all devices
    management_ids = []
    device_map = {}  # device_id -> managementId

    for device_id in device_ids:
        mgmt_id = get_device_management_id(device_id)
        if mgmt_id:
            management_ids.append(mgmt_id)
            device_map[device_id] = mgmt_id
        else:
            print(f"[{ts}] [BULK-CMD] Could not get managementId for device {device_id}")

    if not management_ids:
        return {'success': False, 'error': 'Could not get managementId for any devices'}

    print(f"[{ts}] [BULK-CMD] Got {len(management_ids)} managementIds")

    # Build command data with any SETTINGS parameters
    command_data = {"commandType": command_type}

    if command in SETTINGS_COMMANDS:
        if command == 'SetTimeZone':
            timezone = kwargs.get('timezone', DEFAULT_TIMEZONE)
            command_data["timeZone"] = timezone
            print(f"[{ts}] [BULK-CMD] Setting timezone to: {timezone}")

    # Build the bulk command payload
    payload = {
        "clientData": [{"managementId": mgmt_id} for mgmt_id in management_ids],
        "commandData": command_data
    }

    token = get_token()
    url = f"{JAMF_URL}/api/v2/mdm/commands"

    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), method='POST')
        req.add_header('Authorization', f'Bearer {token}')
        req.add_header('Content-Type', 'application/json')
        req.add_header('Accept', 'application/json')

        with urllib.request.urlopen(req) as response:
            result = json.loads(response.read().decode('utf-8'))
            print(f"[{ts}] [BULK-CMD] Success: {len(result)} commands queued")
            return {
                'success': True,
                'commands_sent': len(management_ids),
                'device_map': device_map,
                'result': result
            }
    except urllib.error.HTTPError as e:
        error_body = e.read().decode('utf-8')
        print(f"[{ts}] [BULK-CMD] Error {e.code}: {error_body}")
        return {'success': False, 'error': f'JAMF API error {e.code}', 'details': error_body}
    except Exception as e:
        print(f"[{ts}] [BULK-CMD] Exception: {e}")
        return {'success': False, 'error': str(e)}
