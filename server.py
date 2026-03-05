"""
HTTP Server module for JAMF Dashboard.
Handles all HTTP request routing and proxying.
"""

import json
import sqlite3
import urllib.request
import urllib.parse
import urllib.error
from http.server import SimpleHTTPRequestHandler
from datetime import datetime, timedelta

from config import (
    JAMF_URL, BADGES, DIGEST_RECIPIENTS, ADMIN_PASSWORD, PROTECTED_COMMANDS,
    ALLOWED_ORIGIN, DIGEST_COOLDOWN_SECONDS, DASHBOARD_URL
)
from database import db_lock, get_db
from jamf_client import get_token, send_mdm_command, send_managed_software_update, COMMAND_TYPE_MAP
from gamification import (
    get_leaderboard, get_streaks, get_achievements, get_challenges,
    get_trends, get_heatmap_data, get_fleet_readiness, get_device_analytics
)
from analytics import get_os_version_stats
from digest import generate_digest_html, send_digest
from bulk_operations import (
    execute_bulk_command, get_operation_status, get_operation_history,
    get_device_command_history, get_last_successful_command,
    clear_stale_commands, get_stale_command_count, get_command_stats,
    clear_pending_commands, clear_failed_commands, clear_timeout_commands,
    get_device_command_stats
)
from command_tracker import check_command_outcomes


class ProxyHandler(SimpleHTTPRequestHandler):

    # Only serve these files - everything else is blocked
    ALLOWED_FILES = {'/jamfdash.html', '/digest.html', '/bulk.html', '/analytics.html', '/shared.js'}

    # Track last digest send time for cooldown (class-level to persist across requests)
    _last_digest_send = None

    def _get_allowed_origin(self):
        """Get the allowed origin for CORS.

        If ALLOWED_ORIGIN is configured, use it.
        Otherwise, validate the request's Origin header against allowed patterns.
        """
        if ALLOWED_ORIGIN:
            return ALLOWED_ORIGIN

        # If no explicit origin configured, validate the request Origin header
        origin = self.headers.get('Origin', '')
        if not origin:
            return None  # No origin header (same-origin request)

        # Allow localhost for development
        if origin.startswith('http://localhost:') or origin.startswith('http://127.0.0.1:'):
            return origin

        # Allow HTTPS origins (production behind Cloudflare)
        if origin.startswith('https://'):
            return origin

        # Reject other origins
        return None

    def send_cors_headers(self):
        """Send CORS headers with origin validation."""
        allowed_origin = self._get_allowed_origin()
        if allowed_origin:
            self.send_header('Access-Control-Allow-Origin', allowed_origin)
            self.send_header('Vary', 'Origin')  # Important for caching
        # If no allowed origin, don't send Access-Control-Allow-Origin at all
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, Accept, X-Admin-Password')

    def send_security_headers(self):
        """Send security headers for all responses."""
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'SAMEORIGIN')
        self.send_header('X-XSS-Protection', '1; mode=block')
        self.send_header('Referrer-Policy', 'strict-origin-when-cross-origin')
        # CSP - allow inline scripts/styles for dashboard, allow same-origin frames for digest preview
        self.send_header('Content-Security-Policy',
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "frame-ancestors 'self'"
        )

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_cors_headers()
        self.send_security_headers()
        self.end_headers()

    def do_GET(self):
        # Parse path and query string
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path.startswith('/api/jamf/'):
            self.proxy_jamf_request('GET')
        elif path.startswith('/api/gamification/'):
            self.handle_gamification_api(path, query)
        elif path.startswith('/api/analytics/'):
            self.handle_analytics_api(path, query)
        elif path == '/api/digest/preview':
            self.handle_digest_preview()
        elif path == '/api/digest/send':
            self.handle_digest_send()
        elif path == '/api/commands':
            # Return list of available commands
            self.send_json_response({'commands': list(COMMAND_TYPE_MAP.keys())})
        elif path.startswith('/api/command/status/'):
            # Get bulk operation status
            operation_id = path.split('/')[-1]
            self.handle_command_status(operation_id)
        elif path == '/api/command/history':
            # Get recent bulk operations
            limit = int(query.get('limit', [10])[0])
            self.send_json_response(get_operation_history(limit))
        elif path.startswith('/api/command/device/'):
            # Get command history for a device
            serial = path.split('/')[-1]
            limit = int(query.get('limit', [10])[0])
            self.send_json_response(get_device_command_history(serial, limit))
        elif path == '/api/command/stale-count':
            # Get count of stale pending commands
            hours = int(query.get('hours', [24])[0])
            count = get_stale_command_count(hours)
            self.send_json_response({'count': count, 'max_age_hours': hours})
        elif path == '/api/command/stats':
            # Get aggregated command statistics
            self.send_json_response(get_command_stats())
        elif path.startswith('/api/command/device-stats/'):
            # Get command stats for a specific device
            serial = path.split('/')[-1]
            self.send_json_response(get_device_command_stats(serial))
        elif path.startswith('/api/device/refresh/'):
            # Refresh device info from JAMF (updates cache)
            device_id = path.split('/')[-1]
            self.handle_device_refresh(device_id)
        elif path == '/api/config/update-deferral':
            # Check configuration profiles for update deferral settings
            self.handle_check_update_deferral()
        elif path == '/api/config':
            # Return full config: trolley metadata + devices + settings
            from devices import TROLLEY_DATA, TROLLEY_CONFIG, get_trolley_device_count
            config_data = {
                'trolleys': {},
                'devices': TROLLEY_DATA,
                'jamf_url': JAMF_URL,
                'dashboard_url': DASHBOARD_URL
            }
            for name, cfg in TROLLEY_CONFIG.items():
                config_data['trolleys'][name] = {
                    **cfg,
                    'device_count': get_trolley_device_count(name)
                }
            self.send_json_response(config_data)
        elif path == '/api/devices':
            # Backward compat - return device mapping
            from devices import TROLLEY_DATA
            self.send_json_response(TROLLEY_DATA)
        elif path == '/' or path == '':
            # Redirect root to dashboard
            self.send_response(302)
            self.send_header('Location', '/jamfdash.html')
            self.end_headers()
        elif path in self.ALLOWED_FILES:
            super().do_GET()
        else:
            self.send_error(404, "Not Found")

    def handle_gamification_api(self, path, query):
        """Handle gamification API endpoints."""
        try:
            if path == '/api/gamification/leaderboard':
                data = get_leaderboard()
            elif path == '/api/gamification/streaks':
                data = get_streaks()
            elif path == '/api/gamification/achievements':
                trolley = query.get('trolley', [None])[0]
                limit = int(query.get('limit', [50])[0])
                data = get_achievements(trolley, limit)
            elif path == '/api/gamification/challenges':
                data = get_challenges()
            elif path == '/api/gamification/badges':
                # Return badge definitions
                data = BADGES
            else:
                self.send_error(404, "Gamification endpoint not found")
                return

            self.send_json_response(data)
        except Exception as e:
            self.send_error_response(500, 'Gamification data unavailable',
                                     log_detail=str(e))

    def handle_analytics_api(self, path, query):
        """Handle analytics API endpoints."""
        try:
            if path == '/api/analytics/trends':
                period = query.get('period', ['30d'])[0]
                days = int(period.replace('d', ''))
                data = get_trends(days)
            elif path == '/api/analytics/heatmap':
                data = get_heatmap_data()
            elif path == '/api/analytics/readiness':
                data = get_fleet_readiness()
            elif path.startswith('/api/analytics/device/'):
                serial = path.split('/')[-1]
                data = get_device_analytics(serial)
            elif path == '/api/analytics/usage':
                # Get all device usage for current period
                data = self.get_all_device_usage(query)
            elif path == '/api/analytics/os-versions':
                # Get OS version statistics
                data = get_os_version_stats()
            elif path == '/api/analytics/cache-status':
                # Get device cache status
                data = self.get_cache_status()
            else:
                self.send_error(404, "Analytics endpoint not found")
                return

            self.send_json_response(data)
        except Exception as e:
            self.send_error_response(500, 'Analytics data unavailable',
                                     log_detail=str(e))

    def get_cache_status(self):
        """Get device info cache status."""
        from devices import TROLLEY_DATA

        with db_lock:
            conn = get_db()
            cursor = conn.cursor()

            # Count cached devices
            trolley_serials = set(TROLLEY_DATA.keys())
            cursor.execute('''
                SELECT COUNT(*), MIN(updated_at), MAX(updated_at)
                FROM device_info_cache
                WHERE serial_number IN ({})
            '''.format(','.join('?' * len(trolley_serials))), tuple(trolley_serials))
            row = cursor.fetchone()
            conn.close()

            cached_count = row[0] if row else 0
            oldest_update = row[1] if row else None
            newest_update = row[2] if row else None

            return {
                'cached_devices': cached_count,
                'total_fleet': len(trolley_serials),
                'cache_complete': cached_count >= len(trolley_serials),
                'oldest_update': oldest_update,
                'newest_update': newest_update,
                'is_empty': cached_count == 0
            }

    def get_all_device_usage(self, query):
        """Get usage statistics for all devices."""
        days = int(query.get('days', [7])[0])
        start_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')

        with db_lock:
            conn = get_db()
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            cursor.execute('''
                SELECT serial_number, SUM(total_usage_minutes) as total_minutes,
                       SUM(sessions_count) as total_sessions,
                       COUNT(DISTINCT date) as active_days
                FROM device_daily_stats
                WHERE date >= ?
                GROUP BY serial_number
                ORDER BY total_minutes DESC
            ''', (start_date,))

            rows = cursor.fetchall()
            conn.close()

            return [dict(row) for row in rows]

    def handle_digest_preview(self):
        """Return digest HTML for preview."""
        try:
            html = generate_digest_html()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_cors_headers()
            self.send_security_headers()
            self.end_headers()
            self.wfile.write(html.encode('utf-8'))
        except Exception as e:
            self.send_error_response(500, 'Failed to generate digest preview',
                                     log_detail=str(e))

    def handle_digest_send(self):
        """Send the digest email with cooldown protection."""
        from datetime import datetime
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        try:
            # Check cooldown
            now = datetime.now()
            if ProxyHandler._last_digest_send:
                elapsed = (now - ProxyHandler._last_digest_send).total_seconds()
                if elapsed < DIGEST_COOLDOWN_SECONDS:
                    remaining = int(DIGEST_COOLDOWN_SECONDS - elapsed)
                    print(f"[{ts}] [DIGEST] Send blocked - cooldown: {remaining}s remaining")
                    self.send_error_response(429, f'Please wait {remaining} seconds before sending again')
                    return

            success = send_digest()
            if success:
                ProxyHandler._last_digest_send = now
                print(f"[{ts}] [DIGEST] Email sent successfully")
                self.send_json_response({'status': 'sent', 'recipients': DIGEST_RECIPIENTS})
            else:
                self.send_error_response(500, 'Failed to send digest - check server logs')
        except Exception as e:
            self.send_error_response(500, 'Failed to send digest email',
                                     log_detail=str(e))

    def send_json_response(self, data):
        """Send a JSON response."""
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_cors_headers()
        self.send_security_headers()
        self.end_headers()
        self.wfile.write(json.dumps(data).encode('utf-8'))

    def send_error_response(self, code, message, log_detail=None):
        """Send an error response with sanitized message.

        Args:
            code: HTTP status code
            message: User-facing error message (sanitized)
            log_detail: Optional detailed message for server logs only
        """
        # Log the detailed error server-side
        from datetime import datetime
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        log_msg = log_detail if log_detail else message
        print(f"[{ts}] [ERROR] HTTP {code}: {log_msg}", flush=True)

        # Send sanitized response to client
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_cors_headers()
        self.send_security_headers()
        self.end_headers()
        self.wfile.write(json.dumps({'error': message}).encode('utf-8'))

    def do_POST(self):
        from datetime import datetime
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        print(f"[{ts}] [DEBUG] POST request received: {self.path}", flush=True)

        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == '/api/command':
            print(f"[{ts}] [DEBUG] Routing to handle_send_command", flush=True)
            self.handle_send_command()
        elif path == '/api/command/update':
            self.handle_update_command()
        elif path == '/api/command/bulk-update':
            self.handle_bulk_update_command()
        elif path == '/api/command/bulk':
            self.handle_bulk_command()
        elif path == '/api/command/clear-stale':
            self.handle_clear_stale()
        elif path == '/api/command/clear-pending':
            self.handle_clear_by_status('pending')
        elif path == '/api/command/clear-failed':
            self.handle_clear_by_status('failed')
        elif path == '/api/command/clear-timeout':
            self.handle_clear_by_status('timeout')
        elif path == '/api/command/device-wallpapers':
            self.handle_device_wallpapers()
        elif path == '/api/analytics/refresh-ios-versions':
            self.handle_refresh_ios_versions()
        elif path == '/api/scheduler/status':
            self.handle_scheduler_status()
        elif path == '/api/scheduler/trigger':
            self.handle_scheduler_trigger()
        elif path.startswith('/api/jamf/'):
            self.proxy_jamf_request('POST')
        else:
            self.send_error(404, "Not Found")

    def handle_send_command(self):
        """Handle sending MDM commands via the new Jamf Pro API."""
        from datetime import datetime
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        try:
            # Read request body
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length).decode('utf-8') if content_length > 0 else '{}'
            data = json.loads(body)

            device_id = data.get('deviceId')
            command = data.get('command')
            print(f"[{ts}] [CMD] Received command '{command}' for device {device_id}", flush=True)

            if not device_id or not command:
                self.send_error_response(400, 'Missing deviceId or command')
                return

            # Check if command is protected
            if command in PROTECTED_COMMANDS:
                valid, error_msg = self.validate_admin_password()
                if not valid:
                    print(f"[{ts}] [SECURITY] Command '{command}' blocked: {error_msg}")
                    self.send_response(403)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('X-Password-Required', 'true')
                    self.send_cors_headers()
                    self.send_security_headers()
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        'error': error_msg,
                        'requires_password': True,
                        'command': command
                    }).encode('utf-8'))
                    return
                print(f"[{ts}] [SECURITY] Command '{command}' authorized")

            # Send the command using the new API
            result = send_mdm_command(device_id, command)

            if result['success']:
                self.send_json_response(result)
            else:
                self.send_error_response(500, result.get('error', 'Command failed'))

        except json.JSONDecodeError:
            self.send_error_response(400, 'Invalid JSON')
        except Exception as e:
            self.send_error_response(500, 'Command failed',
                                     log_detail=f"handle_send_command: {e}")

    def handle_update_command(self):
        """Handle iOS software update command with version type."""
        from datetime import datetime
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        try:
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length).decode('utf-8') if content_length > 0 else '{}'
            data = json.loads(body)

            device_id = data.get('deviceId')
            version_type = data.get('versionType', 'LATEST_ANY')

            if not device_id:
                self.send_error_response(400, 'Missing deviceId')
                return

            # Validate version type
            valid_types = ['LATEST_ANY', 'LATEST_MINOR', 'LATEST_MAJOR', 'SPECIFIC_VERSION']
            if version_type not in valid_types:
                self.send_error_response(400, f'Invalid versionType. Must be one of: {valid_types}')
                return

            print(f"[{ts}] [UPDATE-CMD] Sending update to device {device_id} with version type {version_type}")

            result = send_managed_software_update([device_id], 'DOWNLOAD_INSTALL', version_type)

            if result['success']:
                self.send_json_response(result)
            else:
                self.send_error_response(500, result.get('error', 'Update command failed'))

        except json.JSONDecodeError:
            self.send_error_response(400, 'Invalid JSON')
        except Exception as e:
            self.send_error_response(500, 'Update command failed',
                                     log_detail=f"handle_update_command: {e}")

    def _compare_versions(self, v1, v2):
        """Compare two version strings. Returns -1 if v1<v2, 0 if equal, 1 if v1>v2."""
        if not v1 or not v2 or v1 == 'Unknown' or v2 == 'Unknown':
            return -1  # Assume needs update if unknown
        try:
            parts1 = [int(x) for x in v1.split('.')]
            parts2 = [int(x) for x in v2.split('.')]
            # Pad shorter version with zeros
            while len(parts1) < len(parts2):
                parts1.append(0)
            while len(parts2) < len(parts1):
                parts2.append(0)
            for a, b in zip(parts1, parts2):
                if a < b:
                    return -1
                elif a > b:
                    return 1
            return 0
        except (ValueError, AttributeError):
            return -1  # Assume needs update on parse error

    def handle_bulk_update_command(self):
        """Handle bulk iOS software update command with version type and outcome tracking.

        Checks each device's current OS version against the target version.
        Devices already at target version are marked as 'up_to_date' (blue) without sending command.
        """
        from datetime import datetime
        from devices import TROLLEY_DATA
        from database import db_lock, get_db
        from analytics import get_latest_ios_version
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        try:
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length).decode('utf-8') if content_length > 0 else '{}'
            data = json.loads(body)

            trolley = data.get('trolley')
            version_type = data.get('versionType', 'LATEST_ANY')

            if not trolley:
                self.send_error_response(400, 'Missing trolley')
                return

            # Get device IDs for the trolley
            if trolley == 'all':
                serials = list(TROLLEY_DATA.keys())
            else:
                serials = [s for s, info in TROLLEY_DATA.items() if info['trolley'] == trolley]

            if not serials:
                self.send_error_response(400, f'No devices found for {trolley}')
                return

            # Get JAMF device IDs from serials
            from jamf_client import jamf_api_get
            devices_data = jamf_api_get('JSSResource/mobiledevices')
            if not devices_data:
                self.send_error_response(500, 'Failed to fetch device list')
                return

            serial_to_id = {d['serial_number']: d['id'] for d in devices_data.get('mobile_devices', [])}

            # Get target iOS version (latest available)
            latest_ios = get_latest_ios_version()
            target_version = latest_ios.get('version') if latest_ios else None

            # Get cached OS versions for pre-command state
            cached_versions = {}
            with db_lock:
                conn = get_db()
                cursor = conn.cursor()
                cursor.execute('SELECT serial_number, os_version FROM device_info_cache')
                for row in cursor.fetchall():
                    cached_versions[row[0]] = row[1]
                conn.close()

            # Build device list and separate into needs_update vs already_up_to_date
            devices_list = []
            devices_needing_update = []
            devices_already_current = []

            for serial in serials:
                if serial in serial_to_id:
                    device_id = serial_to_id[serial]
                    current_version = cached_versions.get(serial, 'Unknown')

                    device_info = {
                        'device_id': device_id,
                        'serial': serial,
                        'label': TROLLEY_DATA.get(serial, {}).get('label', serial),
                        'pre_os_version': current_version,
                        'target_os_version': target_version
                    }
                    devices_list.append(device_info)

                    # Check if device is already at or above target version
                    if target_version and self._compare_versions(current_version, target_version) >= 0:
                        devices_already_current.append(device_info)
                    else:
                        devices_needing_update.append(device_info)

            if not devices_list:
                self.send_error_response(400, 'No matching devices found')
                return

            up_to_date_count = len(devices_already_current)
            needs_update_count = len(devices_needing_update)

            print(f"[{ts}] [BULK-UPDATE] Target: {trolley}, Total: {len(devices_list)}, "
                  f"Already current: {up_to_date_count}, Need update: {needs_update_count}")
            print(f"[{ts}] [BULK-UPDATE] Target iOS version: {target_version}")

            # Only send update command to devices that actually need it
            result = {'success': True}
            if devices_needing_update:
                device_ids_to_update = [d['device_id'] for d in devices_needing_update]
                result = send_managed_software_update(device_ids_to_update, 'DOWNLOAD_INSTALL', version_type)

            if result['success']:
                # Create operation tracking record
                operation_id = f'update-{trolley}-{ts.replace(" ", "-").replace(":", "")}'

                with db_lock:
                    conn = get_db()
                    cursor = conn.cursor()

                    # Create bulk operation record with up_to_date_count
                    cursor.execute('''
                        INSERT INTO bulk_operations
                        (operation_id, command, target, device_count, pending_count,
                         up_to_date_count, started_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    ''', (operation_id, 'ScheduleOSUpdate', trolley, len(devices_list),
                          needs_update_count, up_to_date_count, ts))

                    # Create per-device tracking records
                    # Devices already current get 'up_to_date' status immediately
                    for device in devices_already_current:
                        cursor.execute('''
                            INSERT INTO device_commands
                            (operation_id, device_id, serial_number, label, command,
                             command_sent_at, pre_os_version, target_os_version,
                             post_os_version, status, outcome_detected_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'up_to_date', ?)
                        ''', (operation_id, device['device_id'], device['serial'],
                              device['label'], 'ScheduleOSUpdate', ts,
                              device['pre_os_version'], device['target_os_version'],
                              device['pre_os_version'], ts))

                    # Devices needing update get 'pending' status
                    for device in devices_needing_update:
                        cursor.execute('''
                            INSERT INTO device_commands
                            (operation_id, device_id, serial_number, label, command,
                             command_sent_at, pre_os_version, target_os_version, status)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                        ''', (operation_id, device['device_id'], device['serial'],
                              device['label'], 'ScheduleOSUpdate', ts,
                              device['pre_os_version'], device['target_os_version']))

                    conn.commit()
                    conn.close()

                print(f"[{ts}] [BULK-UPDATE] Created tracking: {up_to_date_count} up_to_date, "
                      f"{needs_update_count} pending")

                self.send_json_response({
                    'success': True,
                    'operation_id': operation_id,
                    'command': 'ScheduleOSUpdate',
                    'target': trolley,
                    'total_devices': len(devices_list),
                    'up_to_date': up_to_date_count,
                    'pending': needs_update_count,
                    'devices': devices_list,
                    'version_type': version_type,
                    'target_version': target_version
                })
            else:
                self.send_error_response(500, result.get('error', 'Bulk update command failed'))

        except json.JSONDecodeError:
            self.send_error_response(400, 'Invalid JSON')
        except Exception as e:
            self.send_error_response(500, 'Bulk update command failed',
                                     log_detail=f"handle_bulk_update_command: {e}")

    def handle_bulk_command(self):
        """Handle bulk MDM command execution for a trolley or fleet."""
        from datetime import datetime
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        try:
            # Read request body
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length).decode('utf-8') if content_length > 0 else '{}'
            data = json.loads(body)

            trolley = data.get('trolley')  # 'Red', 'Yellow', 'Green', 'Spare', or 'all'
            command = data.get('command')
            # Optional parameters for specific commands
            timezone = data.get('timezone')  # For SetTimeZone command

            if not trolley or not command:
                self.send_error_response(400, 'Missing trolley or command')
                return

            # Validate trolley
            from devices import get_trolley_names
            valid_trolleys = set(get_trolley_names()) | {'all'}
            if trolley not in valid_trolleys:
                self.send_error_response(400, f'Invalid trolley. Must be one of: {", ".join(sorted(valid_trolleys))}')
                return

            # Check if command is protected (all bulk commands require password)
            if command in PROTECTED_COMMANDS:
                valid, error_msg = self.validate_admin_password()
                if not valid:
                    print(f"[{ts}] [SECURITY] Bulk command '{command}' for {trolley} blocked: {error_msg}")
                    self.send_response(403)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('X-Password-Required', 'true')
                    self.send_cors_headers()
                    self.send_security_headers()
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        'error': error_msg,
                        'requires_password': True,
                        'command': command
                    }).encode('utf-8'))
                    return
                print(f"[{ts}] [SECURITY] Bulk command '{command}' for {trolley} authorized")

            # Execute bulk command with optional parameters
            print(f"[{ts}] [BULK-OP] Executing {command} on {trolley} trolley")
            kwargs = {}
            if timezone:
                kwargs['timezone'] = timezone
            result = execute_bulk_command(trolley, command, **kwargs)

            if result['success']:
                self.send_json_response(result)
            else:
                self.send_error_response(500, result.get('error', 'Bulk command failed'))

        except json.JSONDecodeError:
            self.send_error_response(400, 'Invalid JSON')
        except Exception as e:
            self.send_error_response(500, 'Bulk command failed',
                                     log_detail=f"handle_bulk_command: {e}")

    def handle_clear_stale(self):
        """Handle clearing stale pending commands."""
        from datetime import datetime
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        try:
            # Read optional hours parameter from body
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length).decode('utf-8') if content_length > 0 else '{}'
            data = json.loads(body) if body else {}
            max_age_hours = data.get('hours', 24)

            print(f"[{ts}] [CLEAR-STALE] Clearing commands older than {max_age_hours} hours")
            result = clear_stale_commands(max_age_hours)

            self.send_json_response({
                'success': True,
                'cleared_commands': result['cleared_commands'],
                'cleared_operations': result['cleared_operations'],
                'cutoff_time': result['cutoff_time']
            })

        except Exception as e:
            self.send_error_response(500, 'Failed to clear stale commands',
                                     log_detail=f"handle_clear_stale: {e}")

    def handle_clear_by_status(self, status):
        """Handle clearing commands by status (pending, failed, timeout)."""
        from datetime import datetime
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        try:
            if status == 'pending':
                result = clear_pending_commands()
            elif status == 'failed':
                result = clear_failed_commands()
            elif status == 'timeout':
                result = clear_timeout_commands()
            else:
                self.send_error_response(400, f'Invalid status: {status}')
                return

            self.send_json_response({
                'success': True,
                'cleared': result['cleared'],
                'type': result['type']
            })

        except Exception as e:
            self.send_error_response(500, f'Failed to clear {status} commands',
                                     log_detail=f"handle_clear_by_status({status}): {e}")

    def handle_device_wallpapers(self):
        """Generate and deploy per-device wallpapers with device details."""
        from datetime import datetime
        from devices import TROLLEY_DATA
        from jamf_client import jamf_api_get, send_classic_api_command
        import threading
        import time

        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        try:
            # Check if wallpaper generation is available
            from wallpaper_generator import is_available, generate_device_wallpaper
            if not is_available():
                self.send_error_response(500, 'Wallpaper generation not available - Pillow not installed')
                return

            # Read request body
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length).decode('utf-8') if content_length > 0 else '{}'
            data = json.loads(body)

            trolley = data.get('trolley', 'all')  # 'Red', 'Yellow', 'Green', 'Spare', or 'all'
            single_serial = data.get('serial')  # Optional: single device serial number
            wallpaper_setting = data.get('wallpaper_setting', 3)  # 1=lock, 2=home, 3=both
            show_serial = data.get('show_serial', True)
            show_trolley = data.get('show_trolley', True)

            # If single serial provided, skip trolley validation
            if not single_serial:
                from devices import get_trolley_names
                valid_trolleys = set(get_trolley_names()) | {'all'}
                if trolley not in valid_trolleys:
                    self.send_error_response(400, f'Invalid trolley. Must be one of: {", ".join(sorted(valid_trolleys))}')
                    return

            # Check admin password (wallpaper is a protected command)
            valid, error_msg = self.validate_admin_password()
            if not valid:
                print(f"[{ts}] [SECURITY] Device wallpapers blocked: {error_msg}")
                self.send_response(403)
                self.send_header('Content-Type', 'application/json')
                self.send_header('X-Password-Required', 'true')
                self.send_cors_headers()
                self.send_security_headers()
                self.end_headers()
                self.wfile.write(json.dumps({
                    'error': error_msg,
                    'requires_password': True,
                    'command': 'DeviceWallpapers'
                }).encode('utf-8'))
                return

            # Get device serials - either single device or trolley
            if single_serial:
                # Single device mode
                if single_serial not in TROLLEY_DATA:
                    self.send_error_response(400, f'Device serial {single_serial} not found in fleet')
                    return
                target_serials = [single_serial]
                trolley = 'single'
            elif trolley == 'all':
                target_serials = list(TROLLEY_DATA.keys())
            else:
                target_serials = [s for s, info in TROLLEY_DATA.items() if info['trolley'] == trolley]

            if not target_serials:
                self.send_error_response(400, f'No devices found for {trolley}')
                return

            # Get JAMF device IDs
            devices_data = jamf_api_get('JSSResource/mobiledevices')
            if not devices_data:
                self.send_error_response(500, 'Failed to fetch device list from JAMF')
                return

            serial_to_id = {d['serial_number']: d['id'] for d in devices_data.get('mobile_devices', [])}

            # Build list of devices to process
            devices_to_process = []
            for serial in target_serials:
                if serial in serial_to_id:
                    devices_to_process.append({
                        'serial': serial,
                        'device_id': serial_to_id[serial],
                        'info': TROLLEY_DATA[serial]
                    })

            if not devices_to_process:
                self.send_error_response(400, 'No matching devices found in JAMF')
                return

            print(f"[{ts}] [WALLPAPER] Starting wallpaper deployment for {len(devices_to_process)} devices ({trolley})")

            # Create operation tracking
            operation_id = f'wallpaper-{trolley}-{ts.replace(" ", "-").replace(":", "")}'

            # Track results
            results = {
                'operation_id': operation_id,
                'trolley': trolley,
                'total': len(devices_to_process),
                'success': 0,
                'failed': 0,
                'devices': []
            }

            # Process each device (generate wallpaper + send command)
            def process_devices():
                for device in devices_to_process:
                    device_ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    serial = device['serial']
                    device_id = device['device_id']
                    info = device['info']

                    try:
                        # Generate wallpaper for this device
                        print(f"[{device_ts}] [WALLPAPER] Generating for {info.get('label', serial)}...")
                        wallpaper_b64 = generate_device_wallpaper(
                            device_label=info.get('label', serial),
                            serial_number=serial,
                            trolley=info.get('trolley', 'Unknown'),
                            libcode=info.get('libcode'),
                            show_serial=show_serial,
                            show_trolley=show_trolley
                        )

                        # Send wallpaper command to this device
                        print(f"[{device_ts}] [WALLPAPER] Sending to {info.get('label', serial)}...")
                        result = send_classic_api_command(
                            [device_id],
                            'Wallpaper',
                            wallpaper_content=wallpaper_b64,
                            wallpaper_setting=wallpaper_setting
                        )

                        if result.get('success'):
                            results['success'] += 1
                            results['devices'].append({
                                'serial': serial,
                                'label': info.get('label', serial),
                                'status': 'success'
                            })
                            print(f"[{device_ts}] [WALLPAPER] Success: {info.get('label', serial)}")
                        else:
                            results['failed'] += 1
                            results['devices'].append({
                                'serial': serial,
                                'label': info.get('label', serial),
                                'status': 'failed',
                                'error': result.get('error', 'Unknown error')
                            })
                            print(f"[{device_ts}] [WALLPAPER] Failed: {info.get('label', serial)} - {result.get('error')}")

                        # Rate limit to avoid JAMF throttling
                        time.sleep(0.5)

                    except Exception as e:
                        results['failed'] += 1
                        results['devices'].append({
                            'serial': serial,
                            'label': info.get('label', serial),
                            'status': 'failed',
                            'error': str(e)
                        })
                        print(f"[{device_ts}] [WALLPAPER] Error for {info.get('label', serial)}: {e}")

                final_ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                print(f"[{final_ts}] [WALLPAPER] Deployment complete: {results['success']}/{results['total']} successful")

            # Run in background thread
            thread = threading.Thread(target=process_devices, daemon=True)
            thread.start()

            # Return immediately with operation info
            self.send_json_response({
                'success': True,
                'message': f'Wallpaper deployment started for {len(devices_to_process)} devices',
                'operation_id': operation_id,
                'trolley': trolley,
                'device_count': len(devices_to_process),
                'wallpaper_setting': wallpaper_setting
            })

        except json.JSONDecodeError:
            self.send_error_response(400, 'Invalid JSON')
        except Exception as e:
            self.send_error_response(500, 'Wallpaper deployment failed',
                                     log_detail=f"handle_device_wallpapers: {e}")

    def handle_refresh_ios_versions(self):
        """Handle force refresh of iOS version data - runs in background thread."""
        from datetime import datetime
        import threading
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        def do_refresh():
            """Background refresh task."""
            try:
                from analytics import _ios_release_cache, _ios_support_cache, fetch_ios_releases, fetch_ios_support_info
                from jamf_client import refresh_device_info_cache
                from devices import TROLLEY_DATA

                # Clear the iOS API caches
                _ios_release_cache['data'] = None
                _ios_release_cache['fetched_at'] = None
                _ios_support_cache['data'] = None
                _ios_support_cache['fetched_at'] = None

                print(f"[{ts}] [SYNC] Starting background refresh...")

                # Refresh device cache from JAMF (75 API calls)
                refresh_device_info_cache(set(TROLLEY_DATA.keys()))

                # Fetch fresh iOS release data from external APIs
                fetch_ios_releases()
                fetch_ios_support_info()

                print(f"[{ts}] [SYNC] Background refresh complete")

            except Exception as e:
                print(f"[{ts}] [SYNC] Background refresh error: {e}")

        # Start refresh in background thread
        thread = threading.Thread(target=do_refresh, daemon=True)
        thread.start()

        # Return immediately - don't wait for refresh to complete
        self.send_json_response({
            'success': True,
            'message': 'Refresh started in background. Data will update shortly.',
            'status': 'started'
        })

    def handle_scheduler_status(self):
        """Get scheduler status and statistics."""
        from datetime import datetime
        from config import SCHEDULER_ENABLED, SCHOOL_START_HOUR, SCHOOL_END_HOUR, BATTERY_POLL_INTERVAL_MINUTES

        try:
            from scheduler import get_scheduler

            scheduler = get_scheduler()
            now = datetime.now()

            # Check if currently in school hours
            is_weekday = now.weekday() < 5
            is_school_hours = is_weekday and SCHOOL_START_HOUR <= now.hour < SCHOOL_END_HOUR

            # Get database stats
            from database import db_lock, get_db
            with db_lock:
                conn = get_db()
                cursor = conn.cursor()

                # Battery readings in last 24 hours
                cursor.execute('''
                    SELECT COUNT(*) FROM battery_readings
                    WHERE timestamp > datetime('now', '-1 day')
                ''')
                readings_24h = cursor.fetchone()[0]

                # Active usage sessions
                cursor.execute('''
                    SELECT COUNT(*) FROM usage_sessions WHERE is_active = 1
                ''')
                active_sessions = cursor.fetchone()[0]

                # Total usage sessions today
                cursor.execute('''
                    SELECT COUNT(*) FROM usage_sessions
                    WHERE date(start_time) = date('now')
                ''')
                sessions_today = cursor.fetchone()[0]

                conn.close()

            self.send_json_response({
                'enabled': SCHEDULER_ENABLED,
                'running': scheduler.running,
                'current_time': now.strftime('%Y-%m-%d %H:%M:%S'),
                'is_school_hours': is_school_hours,
                'school_hours': f"{SCHOOL_START_HOUR}:00 - {SCHOOL_END_HOUR}:00",
                'battery_poll_interval_minutes': BATTERY_POLL_INTERVAL_MINUTES,
                'last_battery_poll': scheduler.last_battery_poll.strftime('%Y-%m-%d %H:%M:%S') if scheduler.last_battery_poll else None,
                'last_ios_refresh': scheduler.last_ios_refresh.strftime('%Y-%m-%d %H:%M:%S') if scheduler.last_ios_refresh else None,
                'last_cleanup': scheduler.last_cleanup.strftime('%Y-%m-%d %H:%M:%S') if scheduler.last_cleanup else None,
                'stats': {
                    'battery_readings_24h': readings_24h,
                    'active_sessions': active_sessions,
                    'sessions_today': sessions_today
                }
            })

        except Exception as e:
            self.send_error_response(500, 'Scheduler status unavailable',
                                     log_detail=f"handle_scheduler_status: {e}")

    def handle_scheduler_trigger(self):
        """Manually trigger a scheduler task."""
        from datetime import datetime
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        try:
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length).decode('utf-8') if content_length > 0 else '{}'
            data = json.loads(body)

            task = data.get('task')
            if not task:
                self.send_error_response(400, 'Missing task parameter')
                return

            from scheduler import get_scheduler
            scheduler = get_scheduler()

            if task == 'battery_poll':
                print(f"[{ts}] [API] Manually triggering battery poll...")
                scheduler._poll_device_batteries()
                scheduler.last_battery_poll = datetime.now()
                message = 'Battery poll completed'

            elif task == 'ios_refresh':
                print(f"[{ts}] [API] Manually triggering iOS cache refresh...")
                scheduler._refresh_ios_version_cache()
                scheduler.last_ios_refresh = datetime.now()
                message = 'iOS cache refresh completed'

            elif task == 'cleanup':
                print(f"[{ts}] [API] Manually triggering data cleanup...")
                scheduler._cleanup_old_data()
                scheduler.last_cleanup = datetime.now()
                message = 'Data cleanup completed'

            elif task == 'daily_stats':
                print(f"[{ts}] [API] Manually triggering daily stats update...")
                scheduler._update_daily_stats()
                message = 'Daily stats update completed'

            else:
                self.send_error_response(400, f'Unknown task: {task}')
                return

            self.send_json_response({
                'success': True,
                'message': message,
                'task': task
            })

        except Exception as e:
            self.send_error_response(500, 'Scheduler task failed',
                                     log_detail=f"handle_scheduler_trigger: {e}")

    def handle_command_status(self, operation_id):
        """Handle request for bulk operation status."""
        try:
            # First, check and update outcomes for pending commands
            check_command_outcomes(operation_id)

            # Get current status
            status = get_operation_status(operation_id)

            if status:
                self.send_json_response(status)
            else:
                self.send_error_response(404, 'Operation not found')
        except Exception as e:
            self.send_error_response(500, 'Failed to get command status',
                                     log_detail=f"handle_command_status: {e}")

    def handle_device_refresh(self, device_id):
        """Refresh device info from JAMF and update cache."""
        from datetime import datetime
        from jamf_client import jamf_api_get
        from database import db_lock, get_db

        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        print(f"[{ts}] [REFRESH] Refreshing device info for device {device_id}")

        try:
            # Fetch fresh device details from JAMF
            details = jamf_api_get(f'JSSResource/mobiledevices/id/{device_id}')
            if not details:
                self.send_error_response(404, 'Device not found in JAMF')
                return

            general = details.get('mobile_device', {}).get('general', {})
            serial = general.get('serial_number')
            os_version = general.get('os_version', 'Unknown')
            battery_level = general.get('battery_level')
            last_inventory = general.get('last_inventory_update_utc') or general.get('last_inventory_update')
            name = general.get('name') or general.get('device_name')
            model = general.get('model')

            # Update cache
            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            with db_lock:
                conn = get_db()
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT OR REPLACE INTO device_info_cache
                    (device_id, serial_number, name, os_version, battery_level,
                     last_inventory_update, model, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ''', (device_id, serial, name, os_version, battery_level, last_inventory, model, now_str))
                conn.commit()
                conn.close()

            print(f"[{ts}] [REFRESH] Device {device_id} refreshed: {name}, iOS {os_version}, {battery_level}%")

            self.send_json_response({
                'success': True,
                'device_id': device_id,
                'serial_number': serial,
                'name': name,
                'os_version': os_version,
                'battery_level': battery_level,
                'last_inventory_update': last_inventory
            })

        except Exception as e:
            self.send_error_response(500, 'Failed to refresh device',
                                     log_detail=f"handle_device_refresh({device_id}): {e}")

    def handle_check_update_deferral(self):
        """Check configuration profiles for software update deferral settings."""
        from datetime import datetime
        from jamf_client import jamf_api_get
        import re

        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        print(f"[{ts}] [CONFIG] Checking for update deferral settings...")

        try:
            # Get all configuration profiles
            profiles = jamf_api_get('JSSResource/mobiledeviceconfigurationprofiles')
            if not profiles:
                self.send_error_response(500, 'Could not fetch configuration profiles')
                return

            profile_list = profiles.get('configuration_profiles', [])
            results = {
                'total_profiles': len(profile_list),
                'profiles_with_deferral': [],
                'deferral_found': False
            }

            for p in profile_list:
                profile_id = p.get('id')
                profile_name = p.get('name')

                # Get full profile details
                detail = jamf_api_get(f'JSSResource/mobiledeviceconfigurationprofiles/id/{profile_id}')
                if not detail:
                    continue

                general = detail.get('configuration_profile', {}).get('general', {})
                payloads = general.get('payloads', '')

                # Look for update deferral keywords
                deferral_info = {}
                if 'forceDelayedSoftwareUpdates' in payloads:
                    deferral_info['forceDelayedSoftwareUpdates'] = True
                    # Check if it's true or false
                    if '<true/>' in payloads[payloads.find('forceDelayedSoftwareUpdates'):payloads.find('forceDelayedSoftwareUpdates')+100]:
                        deferral_info['enabled'] = True
                    else:
                        deferral_info['enabled'] = False

                if 'enforcedSoftwareUpdateDelay' in payloads:
                    match = re.search(r'enforcedSoftwareUpdateDelay</key>\s*<integer>(\d+)</integer>', payloads)
                    if match:
                        deferral_info['delay_days'] = int(match.group(1))

                if deferral_info:
                    results['deferral_found'] = True
                    results['profiles_with_deferral'].append({
                        'id': profile_id,
                        'name': profile_name,
                        'settings': deferral_info
                    })
                    print(f"[{ts}] [CONFIG] Found deferral in '{profile_name}': {deferral_info}")

            if not results['deferral_found']:
                print(f"[{ts}] [CONFIG] No update deferral settings found in any profile")

            self.send_json_response(results)

        except Exception as e:
            self.send_error_response(500, 'Failed to check update deferral settings',
                                     log_detail=f"handle_check_update_deferral: {e}")

    def is_protected_command(self, path):
        """Check if the request is for a protected MDM command."""
        # Path format: /JSSResource/mobiledevicecommands/command/{CommandName}/id/{id}
        if '/mobiledevicecommands/command/' in path:
            for cmd in PROTECTED_COMMANDS:
                if f'/command/{cmd}/' in path or f'/command/{cmd}?' in path:
                    return cmd
        return None

    def validate_admin_password(self):
        """Validate the admin password from request header."""
        if not ADMIN_PASSWORD:
            # No password configured - reject all protected commands
            return False, "ADMIN_PASSWORD not configured on server"

        provided_password = self.headers.get('X-Admin-Password', '')
        if not provided_password:
            return False, "Password required for this command"

        if provided_password != ADMIN_PASSWORD:
            return False, "Invalid password"

        return True, None

    def proxy_jamf_request(self, method):
        """Proxy request to JAMF with server-side authentication."""
        try:
            # Get the JAMF path (remove /api/jamf prefix)
            jamf_path = self.path[10:]  # len('/api/jamf/') = 10

            # Check if this is a protected command
            protected_cmd = self.is_protected_command(jamf_path)
            if protected_cmd:
                valid, error_msg = self.validate_admin_password()
                if not valid:
                    from datetime import datetime
                    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    print(f"[{ts}] [SECURITY] Protected command '{protected_cmd}' blocked: {error_msg}")
                    # Use 403 Forbidden for our password check (not 401, which JAMF might also return)
                    self.send_response(403)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('X-Password-Required', 'true')
                    self.send_cors_headers()
                    self.send_security_headers()
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        'error': error_msg,
                        'requires_password': True,
                        'command': protected_cmd
                    }).encode('utf-8'))
                    return
                from datetime import datetime
                ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                print(f"[{ts}] [SECURITY] Protected command '{protected_cmd}' authorized")

            url = f"{JAMF_URL}/{jamf_path}"

            # Get auth token
            token = get_token()

            # Build request
            if method == 'POST':
                content_length = int(self.headers.get('Content-Length', 0))
                post_data = self.rfile.read(content_length) if content_length > 0 else None
                req = urllib.request.Request(url, data=post_data, method='POST')
                content_type = self.headers.get('Content-Type', 'application/json')
                req.add_header('Content-Type', content_type)
            else:
                req = urllib.request.Request(url)

            req.add_header('Authorization', f'Bearer {token}')
            req.add_header('Accept', 'application/json')

            # Make request
            with urllib.request.urlopen(req) as response:
                data = response.read()
                status = response.status
                from datetime import datetime
                ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                # Log response for debugging commands
                if '/mobiledevicecommands/' in jamf_path:
                    print(f"[{ts}] [JAMF-CMD] Response {status}: {data[:500]}")
                self.send_response(status)
                self.send_header('Content-Type', response.headers.get('Content-Type', 'application/json'))
                self.send_cors_headers()
                self.send_security_headers()
                self.end_headers()
                self.wfile.write(data)

        except urllib.error.HTTPError as e:
            from datetime import datetime
            ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            error_body = e.read()
            print(f"[{ts}] [JAMF-ERROR] HTTP {e.code}: {error_body[:500]}")
            self.send_response(e.code)
            self.send_header('Content-Type', 'application/json')
            self.send_cors_headers()
            self.send_security_headers()
            self.end_headers()
            # Pass through JAMF's error response (it's already sanitized by JAMF)
            self.wfile.write(error_body)
        except ValueError as e:
            # Missing credentials - log detail but sanitize client message
            from datetime import datetime
            ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            print(f"[{ts}] [ERROR] JAMF proxy ValueError: {e}")
            self.send_response(500)
            self.send_header('Content-Type', 'application/json')
            self.send_cors_headers()
            self.send_security_headers()
            self.end_headers()
            self.wfile.write(json.dumps({'error': 'JAMF API configuration error'}).encode('utf-8'))
        except Exception as e:
            from datetime import datetime
            ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            print(f"[{ts}] [ERROR] JAMF proxy error: {e}")
            self.send_response(500)
            self.send_header('Content-Type', 'application/json')
            self.send_cors_headers()
            self.send_security_headers()
            self.end_headers()
            self.wfile.write(json.dumps({'error': 'JAMF API request failed'}).encode('utf-8'))

    def log_message(self, format, *args):
        from datetime import datetime
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        path = str(args[0]) if args else ''
        if '/api/jamf/' in path:
            print(f"[{ts}] [JAMF] {args[0]}")
        else:
            print(f"[{ts}] [STATIC] {args[0]}")
