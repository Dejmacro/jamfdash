"""
Bulk operations module for JAMF Dashboard.
Handles bulk MDM command execution and tracking.
"""

import json
import uuid
from datetime import datetime

from database import db_lock, get_db
from devices import TROLLEY_DATA, get_trolley_serials
from jamf_client import send_bulk_mdm_command, send_classic_api_command, get_device_last_contact, jamf_api_get, CLASSIC_API_COMMANDS


def get_device_ids_by_trolley(trolley):
    """Get JAMF device IDs for a trolley by fetching from API.

    Args:
        trolley: 'Red', 'Yellow', 'Green', or 'all'

    Returns:
        list of dicts with device_id, serial, label, trolley
    """
    # Get serials for the trolley
    trolley_serials = get_trolley_serials(trolley)

    # Fetch all mobile devices from JAMF
    devices_response = jamf_api_get('JSSResource/mobiledevices')
    if not devices_response:
        return []

    mobile_devices = devices_response.get('mobile_devices', [])

    # Match serials to device IDs
    matched_devices = []
    for device in mobile_devices:
        serial = device.get('serial_number')
        if serial in trolley_serials:
            info = trolley_serials[serial]
            matched_devices.append({
                'device_id': device.get('id'),
                'serial': serial,
                'label': info['label'],
                'trolley': info['trolley']
            })

    return matched_devices


def create_bulk_operation(command, target, device_count):
    """Create a new bulk operation record.

    Args:
        command: The command type (e.g., 'RestartDevice')
        target: The target trolley or 'all'
        device_count: Number of devices

    Returns:
        operation_id (UUID string)
    """
    operation_id = str(uuid.uuid4())
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO bulk_operations
            (operation_id, command, target, device_count, pending_count, started_at)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (operation_id, command, target, device_count, device_count, ts))
        conn.commit()
        conn.close()

    return operation_id


def create_device_command(operation_id, device_id, serial, label, command, pre_contact):
    """Create a device command tracking record.

    Args:
        operation_id: The bulk operation ID
        device_id: JAMF device ID
        serial: Device serial number
        label: Device label (e.g., 'Red1')
        command: Command type
        pre_contact: Last contact time before command

    Returns:
        device_command record ID
    """
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO device_commands
            (operation_id, device_id, serial_number, label, command, command_sent_at, pre_command_contact, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')
        ''', (operation_id, device_id, serial, label, command, ts, pre_contact))
        record_id = cursor.lastrowid
        conn.commit()
        conn.close()

    return record_id


def execute_bulk_command(trolley, command, **kwargs):
    """Execute a bulk MDM command for a trolley or fleet.

    Args:
        trolley: 'Red', 'Yellow', 'Green', 'Spare', or 'all'
        command: Command type (e.g., 'RestartDevice', 'SetTimeZone')
        **kwargs: Additional parameters for specific commands:
            - timezone: For SetTimeZone command

    Returns:
        dict with operation_id, success status, and initial results
    """
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"[{ts}] [BULK-OP] Starting {command} for {trolley} trolley")

    # Get devices for the trolley
    devices = get_device_ids_by_trolley(trolley)

    if not devices:
        return {
            'success': False,
            'error': f'No devices found for trolley: {trolley}'
        }

    print(f"[{ts}] [BULK-OP] Found {len(devices)} devices")

    # Create bulk operation record
    operation_id = create_bulk_operation(command, trolley, len(devices))

    # Get pre-command contact times and create tracking records
    device_ids = []
    for device in devices:
        pre_contact = get_device_last_contact(device['device_id'])
        create_device_command(
            operation_id,
            device['device_id'],
            device['serial'],
            device['label'],
            command,
            pre_contact
        )
        device_ids.append(device['device_id'])

    # Send the bulk command - use Classic API for certain commands
    if command in CLASSIC_API_COMMANDS:
        print(f"[{ts}] [BULK-OP] Using Classic API for {command}")
        result = send_classic_api_command(device_ids, command, **kwargs)
    else:
        result = send_bulk_mdm_command(device_ids, command, **kwargs)

    if result['success']:
        print(f"[{ts}] [BULK-OP] Commands sent successfully to {result.get('commands_sent', 0)} devices")
        return {
            'success': True,
            'operation_id': operation_id,
            'command': command,
            'target': trolley,
            'total_devices': len(devices),
            'commands_sent': result.get('commands_sent', 0),
            'devices': devices
        }
    else:
        # Mark operation as failed
        update_operation_status(operation_id, failed_count=len(devices), is_complete=True)
        return {
            'success': False,
            'operation_id': operation_id,
            'error': result.get('error', 'Failed to send commands')
        }


def update_operation_status(operation_id, success_count=None, pending_count=None,
                            timeout_count=None, failed_count=None, is_complete=False):
    """Update bulk operation status counts."""
    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        updates = []
        params = []

        if success_count is not None:
            updates.append('success_count = ?')
            params.append(success_count)
        if pending_count is not None:
            updates.append('pending_count = ?')
            params.append(pending_count)
        if timeout_count is not None:
            updates.append('timeout_count = ?')
            params.append(timeout_count)
        if failed_count is not None:
            updates.append('failed_count = ?')
            params.append(failed_count)
        if is_complete:
            updates.append('is_complete = 1')
            updates.append('completed_at = ?')
            params.append(datetime.now().strftime('%Y-%m-%d %H:%M:%S'))

        if updates:
            params.append(operation_id)
            cursor.execute(f'''
                UPDATE bulk_operations
                SET {', '.join(updates)}
                WHERE operation_id = ?
            ''', params)
            conn.commit()

        conn.close()


def get_operation_status(operation_id):
    """Get the current status of a bulk operation.

    Returns:
        dict with operation details and per-device results
    """
    with db_lock:
        conn = get_db()
        conn.row_factory = lambda c, r: dict(zip([col[0] for col in c.description], r))
        cursor = conn.cursor()

        # Get operation summary
        cursor.execute('''
            SELECT * FROM bulk_operations WHERE operation_id = ?
        ''', (operation_id,))
        operation = cursor.fetchone()

        if not operation:
            conn.close()
            return None

        # Get per-device results
        cursor.execute('''
            SELECT device_id, serial_number, label, status, response_time_seconds, error_message
            FROM device_commands
            WHERE operation_id = ?
            ORDER BY label
        ''', (operation_id,))
        devices = cursor.fetchall()

        conn.close()

    # Calculate elapsed time
    started_at = datetime.strptime(operation['started_at'], '%Y-%m-%d %H:%M:%S')
    elapsed_seconds = int((datetime.now() - started_at).total_seconds())

    return {
        'operation_id': operation_id,
        'command': operation['command'],
        'target': operation['target'],
        'started_at': operation['started_at'],
        'elapsed_seconds': elapsed_seconds,
        'devices': {
            'total': operation['device_count'],
            'success': operation['success_count'],
            'pending': operation['pending_count'],
            'timeout': operation['timeout_count'],
            'failed': operation['failed_count'],
            'up_to_date': operation.get('up_to_date_count', 0)
        },
        'results': devices,
        'is_complete': bool(operation['is_complete'])
    }


def get_operation_history(limit=10):
    """Get recent bulk operations.

    Args:
        limit: Maximum number of operations to return

    Returns:
        list of operation summaries
    """
    with db_lock:
        conn = get_db()
        conn.row_factory = lambda c, r: dict(zip([col[0] for col in c.description], r))
        cursor = conn.cursor()

        cursor.execute('''
            SELECT operation_id, command, target, device_count, success_count,
                   pending_count, timeout_count, failed_count, started_at,
                   completed_at, is_complete
            FROM bulk_operations
            ORDER BY started_at DESC
            LIMIT ?
        ''', (limit,))
        operations = cursor.fetchall()

        conn.close()

    return operations


def get_device_command_history(serial_number, limit=10):
    """Get command history for a specific device.

    Args:
        serial_number: Device serial number
        limit: Maximum number of commands to return

    Returns:
        list of command records
    """
    with db_lock:
        conn = get_db()
        conn.row_factory = lambda c, r: dict(zip([col[0] for col in c.description], r))
        cursor = conn.cursor()

        cursor.execute('''
            SELECT command, command_sent_at, status, response_time_seconds
            FROM device_commands
            WHERE serial_number = ?
            ORDER BY command_sent_at DESC
            LIMIT ?
        ''', (serial_number, limit))
        commands = cursor.fetchall()

        conn.close()

    return commands


def clear_stale_commands(max_age_hours=24):
    """Clear stale pending commands and incomplete operations.

    This marks old pending commands as timeout and completes their operations.

    Args:
        max_age_hours: Commands older than this are considered stale (default 24 hours)

    Returns:
        dict with counts of cleared items
    """
    from datetime import timedelta
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    cutoff = (datetime.now() - timedelta(hours=max_age_hours)).strftime('%Y-%m-%d %H:%M:%S')

    cleared_commands = 0
    cleared_operations = 0

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        # Mark old pending commands as timeout
        cursor.execute('''
            UPDATE device_commands
            SET status = 'timeout',
                outcome_detected_at = ?,
                error_message = 'Cleared as stale (pending > 24 hours)'
            WHERE status = 'pending' AND command_sent_at < ?
        ''', (ts, cutoff))
        cleared_commands = cursor.rowcount

        # Get operations that have stale commands
        cursor.execute('''
            SELECT DISTINCT operation_id FROM device_commands
            WHERE outcome_detected_at = ? AND error_message LIKE 'Cleared as stale%'
        ''', (ts,))
        stale_op_ids = [row[0] for row in cursor.fetchall()]

        conn.commit()
        conn.close()

    # Update counts for affected operations
    for op_id in stale_op_ids:
        from command_tracker import update_operation_counts
        update_operation_counts(op_id)
        cleared_operations += 1

    print(f"[{ts}] [STALE] Cleared {cleared_commands} stale commands from {cleared_operations} operations")

    return {
        'cleared_commands': cleared_commands,
        'cleared_operations': cleared_operations,
        'cutoff_time': cutoff
    }


def get_stale_command_count(max_age_hours=24):
    """Get count of stale pending commands.

    Args:
        max_age_hours: Commands older than this are considered stale

    Returns:
        int count of stale commands
    """
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(hours=max_age_hours)).strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        cursor.execute('''
            SELECT COUNT(*) FROM device_commands
            WHERE status = 'pending' AND command_sent_at < ?
        ''', (cutoff,))
        count = cursor.fetchone()[0]

        conn.close()

    return count


def get_command_stats():
    """Get aggregated command statistics by status and command type.

    Returns:
        dict with pending, failed, timeout counts and breakdowns by command type
    """
    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        # Get counts by status
        cursor.execute('''
            SELECT status, COUNT(*) as count
            FROM device_commands
            WHERE status IN ('pending', 'failed', 'timeout')
            GROUP BY status
        ''')
        status_counts = {row[0]: row[1] for row in cursor.fetchall()}

        # Get breakdown by command type for each status
        cursor.execute('''
            SELECT status, command, COUNT(*) as count,
                   GROUP_CONCAT(DISTINCT error_message) as errors
            FROM device_commands
            WHERE status IN ('pending', 'failed', 'timeout')
            GROUP BY status, command
            ORDER BY count DESC
        ''')

        breakdown = {'pending': [], 'failed': [], 'timeout': []}
        for row in cursor.fetchall():
            status, command, count, errors = row
            breakdown[status].append({
                'command': command,
                'count': count,
                'errors': errors.split(',') if errors else []
            })

        conn.close()

    return {
        'pending_count': status_counts.get('pending', 0),
        'failed_count': status_counts.get('failed', 0),
        'timeout_count': status_counts.get('timeout', 0),
        'breakdown': breakdown
    }


def clear_pending_commands():
    """Clear all pending commands by marking them as cancelled.

    Returns:
        dict with count of cleared commands
    """
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        cursor.execute('''
            UPDATE device_commands
            SET status = 'timeout',
                outcome_detected_at = ?,
                error_message = 'Manually cleared (pending)'
            WHERE status = 'pending'
        ''', (ts,))
        cleared = cursor.rowcount

        # Get affected operations
        cursor.execute('''
            SELECT DISTINCT operation_id FROM device_commands
            WHERE outcome_detected_at = ? AND error_message = 'Manually cleared (pending)'
        ''', (ts,))
        op_ids = [row[0] for row in cursor.fetchall()]

        conn.commit()
        conn.close()

    # Update operation counts
    for op_id in op_ids:
        from command_tracker import update_operation_counts
        update_operation_counts(op_id)

    print(f"[{ts}] [CLEAR] Cleared {cleared} pending commands")
    return {'cleared': cleared, 'type': 'pending'}


def clear_failed_commands():
    """Clear all failed commands by removing them from tracking.

    Returns:
        dict with count of cleared commands
    """
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        # Get count before deleting
        cursor.execute('SELECT COUNT(*) FROM device_commands WHERE status = "failed"')
        count = cursor.fetchone()[0]

        # Delete failed commands
        cursor.execute('DELETE FROM device_commands WHERE status = "failed"')

        conn.commit()
        conn.close()

    print(f"[{ts}] [CLEAR] Cleared {count} failed commands")
    return {'cleared': count, 'type': 'failed'}


def clear_timeout_commands():
    """Clear all timeout commands by removing them from tracking.

    Returns:
        dict with count of cleared commands
    """
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        # Get count before deleting
        cursor.execute('SELECT COUNT(*) FROM device_commands WHERE status = "timeout"')
        count = cursor.fetchone()[0]

        # Delete timeout commands
        cursor.execute('DELETE FROM device_commands WHERE status = "timeout"')

        conn.commit()
        conn.close()

    print(f"[{ts}] [CLEAR] Cleared {count} timeout commands")
    return {'cleared': count, 'type': 'timeout'}


def get_device_command_stats(serial_number):
    """Get command statistics for a specific device.

    Args:
        serial_number: Device serial number

    Returns:
        dict with pending, failed, success counts and recent commands
    """
    with db_lock:
        conn = get_db()
        conn.row_factory = lambda c, r: dict(zip([col[0] for col in c.description], r))
        cursor = conn.cursor()

        # Get counts by status
        cursor.execute('''
            SELECT status, COUNT(*) as count
            FROM device_commands
            WHERE serial_number = ?
            GROUP BY status
        ''', (serial_number,))
        status_counts = {row['status']: row['count'] for row in cursor.fetchall()}

        # Get recent commands with details
        cursor.execute('''
            SELECT command, status, command_sent_at, outcome_detected_at,
                   response_time_seconds, error_message
            FROM device_commands
            WHERE serial_number = ?
            ORDER BY command_sent_at DESC
            LIMIT 20
        ''', (serial_number,))
        recent = cursor.fetchall()

        conn.close()

    return {
        'serial_number': serial_number,
        'pending': status_counts.get('pending', 0),
        'success': status_counts.get('success', 0),
        'failed': status_counts.get('failed', 0),
        'timeout': status_counts.get('timeout', 0),
        'recent_commands': recent
    }


def get_last_successful_command(serial_number, command_type=None):
    """Get the last successful command for a device.

    Args:
        serial_number: Device serial number
        command_type: Optional command type filter (e.g., 'RestartDevice')

    Returns:
        dict with command details or None
    """
    with db_lock:
        conn = get_db()
        conn.row_factory = lambda c, r: dict(zip([col[0] for col in c.description], r))
        cursor = conn.cursor()

        if command_type:
            cursor.execute('''
                SELECT command, command_sent_at, outcome_detected_at, response_time_seconds
                FROM device_commands
                WHERE serial_number = ? AND command = ? AND status = 'success'
                ORDER BY command_sent_at DESC
                LIMIT 1
            ''', (serial_number, command_type))
        else:
            cursor.execute('''
                SELECT command, command_sent_at, outcome_detected_at, response_time_seconds
                FROM device_commands
                WHERE serial_number = ? AND status = 'success'
                ORDER BY command_sent_at DESC
                LIMIT 1
            ''', (serial_number,))

        result = cursor.fetchone()
        conn.close()

    return result
