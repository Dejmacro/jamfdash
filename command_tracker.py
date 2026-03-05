"""
Command outcome tracker module for JAMF Dashboard.
Polls JAMF API to verify command outcomes (device came back online).
"""

from datetime import datetime, timezone, timedelta

from config import COMMAND_TIMEOUT_SECONDS
from database import db_lock, get_db
from jamf_client import get_device_last_contact, get_command_status_from_history


# Server timezone offset from UTC (AEST = UTC+10)
# TODO: Make this configurable or detect automatically
SERVER_TZ_OFFSET_HOURS = 10


def get_pending_commands(operation_id=None, include_extended=False):
    """Get all pending device commands.

    Args:
        operation_id: Optional filter by operation ID
        include_extended: Also include extended_pending commands

    Returns:
        list of pending command records
    """
    with db_lock:
        conn = get_db()
        conn.row_factory = lambda c, r: dict(zip([col[0] for col in c.description], r))
        cursor = conn.cursor()

        status_filter = "status IN ('pending', 'extended_pending')" if include_extended else "status = 'pending'"

        if operation_id:
            cursor.execute(f'''
                SELECT id, operation_id, device_id, serial_number, label, command,
                       command_sent_at, pre_command_contact, pre_os_version, target_os_version
                FROM device_commands
                WHERE operation_id = ? AND {status_filter}
            ''', (operation_id,))
        else:
            cursor.execute(f'''
                SELECT id, operation_id, device_id, serial_number, label, command,
                       command_sent_at, pre_command_contact, pre_os_version, target_os_version
                FROM device_commands
                WHERE {status_filter}
            ''')

        commands = cursor.fetchall()
        conn.close()

    return commands


def mark_command_success(command_id, post_contact_time):
    """Mark a device command as successful.

    Args:
        command_id: The device_commands record ID
        post_contact_time: The device's contact time after command
    """
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        # Get command_sent_at to calculate response time
        cursor.execute('SELECT command_sent_at FROM device_commands WHERE id = ?', (command_id,))
        row = cursor.fetchone()

        response_time = None
        if row:
            sent_at = datetime.strptime(row[0], '%Y-%m-%d %H:%M:%S')
            response_time = int((datetime.now() - sent_at).total_seconds())

        cursor.execute('''
            UPDATE device_commands
            SET status = 'success',
                post_command_contact = ?,
                outcome_detected_at = ?,
                response_time_seconds = ?
            WHERE id = ?
        ''', (post_contact_time, ts, response_time, command_id))

        conn.commit()
        conn.close()


def mark_command_timeout(command_id):
    """Mark a device command as timed out."""
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        cursor.execute('''
            UPDATE device_commands
            SET status = 'timeout',
                outcome_detected_at = ?,
                error_message = 'Device did not respond within timeout period'
            WHERE id = ?
        ''', (ts, command_id))

        conn.commit()
        conn.close()


def mark_command_failed(command_id, error_message):
    """Mark a device command as failed."""
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        cursor.execute('''
            UPDATE device_commands
            SET status = 'failed',
                outcome_detected_at = ?,
                error_message = ?
            WHERE id = ?
        ''', (ts, error_message, command_id))

        conn.commit()
        conn.close()


def mark_command_up_to_date(command_id, current_version):
    """Mark a device command as up_to_date (device already on target version)."""
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        cursor.execute('''
            UPDATE device_commands
            SET status = 'up_to_date',
                post_os_version = ?,
                outcome_detected_at = ?,
                response_time_seconds = 0
            WHERE id = ?
        ''', (current_version, ts, command_id))

        conn.commit()
        conn.close()


def mark_update_success(command_id, new_version):
    """Mark an iOS update command as successful (version changed)."""
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        # Get command_sent_at to calculate response time
        cursor.execute('SELECT command_sent_at FROM device_commands WHERE id = ?', (command_id,))
        row = cursor.fetchone()

        response_time = None
        if row:
            sent_at = datetime.strptime(row[0], '%Y-%m-%d %H:%M:%S')
            response_time = int((datetime.now() - sent_at).total_seconds())

        cursor.execute('''
            UPDATE device_commands
            SET status = 'success',
                post_os_version = ?,
                outcome_detected_at = ?,
                response_time_seconds = ?
            WHERE id = ?
        ''', (new_version, ts, response_time, command_id))

        conn.commit()
        conn.close()


def mark_command_extended_pending(command_id):
    """Mark a device command as extended_pending (device offline, waiting longer)."""
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        cursor.execute('''
            UPDATE device_commands
            SET status = 'extended_pending',
                error_message = 'Device offline - extended wait'
            WHERE id = ?
        ''', (command_id,))

        conn.commit()
        conn.close()


def update_operation_counts(operation_id):
    """Recalculate and update operation status counts."""
    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        # Count statuses
        cursor.execute('''
            SELECT status, COUNT(*) as count
            FROM device_commands
            WHERE operation_id = ?
            GROUP BY status
        ''', (operation_id,))

        counts = {row[0]: row[1] for row in cursor.fetchall()}

        success_count = counts.get('success', 0)
        pending_count = counts.get('pending', 0)
        extended_pending_count = counts.get('extended_pending', 0)
        timeout_count = counts.get('timeout', 0)
        failed_count = counts.get('failed', 0)
        up_to_date_count = counts.get('up_to_date', 0)

        # Operation is complete when no pending or extended_pending commands remain
        is_complete = (pending_count == 0 and extended_pending_count == 0)

        cursor.execute('''
            UPDATE bulk_operations
            SET success_count = ?,
                pending_count = ?,
                timeout_count = ?,
                failed_count = ?,
                up_to_date_count = ?,
                is_complete = ?,
                completed_at = CASE WHEN ? = 1 THEN ? ELSE completed_at END
            WHERE operation_id = ?
        ''', (
            success_count, pending_count + extended_pending_count, timeout_count, failed_count,
            up_to_date_count,
            1 if is_complete else 0,
            1 if is_complete else 0,
            datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            operation_id
        ))

        conn.commit()
        conn.close()

    return {
        'success': success_count,
        'pending': pending_count,
        'extended_pending': extended_pending_count,
        'timeout': timeout_count,
        'failed': failed_count,
        'up_to_date': up_to_date_count,
        'is_complete': is_complete
    }


def parse_jamf_timestamp(ts_str):
    """Parse a JAMF timestamp string to UTC datetime.

    JAMF can return timestamps in various formats:
    - ISO 8601: "2026-01-25T14:43:30.123Z"
    - ISO with offset: "2026-01-25T14:43:30.123+00:00"

    Returns a timezone-aware datetime in UTC.
    """
    if not ts_str:
        return None

    try:
        # Handle Z suffix (indicates UTC)
        ts_str = ts_str.replace('Z', '+00:00')
        # Handle milliseconds - fromisoformat doesn't like .123+00:00
        if '.' in ts_str and '+' in ts_str:
            # Split off the timezone
            base, tz = ts_str.rsplit('+', 1)
            # Truncate milliseconds to 6 digits max
            if '.' in base:
                date_part, ms_part = base.split('.')
                ms_part = ms_part[:6]  # microseconds max
                ts_str = f"{date_part}.{ms_part}+{tz}"
        dt = datetime.fromisoformat(ts_str)
        # Convert to UTC if it has timezone info
        if dt.tzinfo:
            return dt.astimezone(timezone.utc)
        return dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError) as e:
        print(f"[TRACKER] Failed to parse timestamp '{ts_str}': {e}")
        return None


def local_to_utc(dt_naive):
    """Convert a naive local datetime to UTC datetime.

    Assumes the naive datetime is in server's local timezone (AEST = UTC+10).
    """
    if dt_naive is None:
        return None
    # Create timezone-aware datetime in local time
    local_tz = timezone(timedelta(hours=SERVER_TZ_OFFSET_HOURS))
    dt_local = dt_naive.replace(tzinfo=local_tz)
    # Convert to UTC
    return dt_local.astimezone(timezone.utc)


def get_cached_os_version(serial_number):
    """Get OS version from local cache (no API call).

    Args:
        serial_number: Device serial number

    Returns:
        OS version string or None if not cached
    """
    with db_lock:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT os_version FROM device_info_cache WHERE serial_number = ?
        ''', (serial_number,))
        row = cursor.fetchone()
        conn.close()
        return row[0] if row else None


def is_device_offline(serial_number, hours_threshold=24):
    """Check if device has been offline beyond threshold using cached data.

    Args:
        serial_number: Device serial number
        hours_threshold: Hours without contact to be considered offline

    Returns:
        True if offline beyond threshold
    """
    with db_lock:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT last_inventory_update FROM device_info_cache WHERE serial_number = ?
        ''', (serial_number,))
        row = cursor.fetchone()
        conn.close()

        if not row or not row[0]:
            return True  # No cache data, assume offline

        try:
            last_contact = datetime.fromisoformat(row[0].replace('Z', '+00:00'))
            age_hours = (datetime.now(timezone.utc) - last_contact).total_seconds() / 3600
            return age_hours > hours_threshold
        except (ValueError, TypeError):
            return True


# Extended timeout for update commands (24 hours - updates can take time)
UPDATE_COMMAND_TIMEOUT_SECONDS = 86400  # 24 hours
EXTENDED_PENDING_THRESHOLD_HOURS = 24  # Mark as extended pending after 24h offline


def check_command_outcomes(operation_id=None):
    """Check all pending commands and update their status.

    This function:
    1. Gets all pending commands (optionally for a specific operation)
    2. For update commands (ScheduleOSUpdate):
       - Uses cached OS version (no API calls)
       - Compares pre_os_version with current cached version
       - Marks as success/up_to_date/extended_pending/timeout
    3. For other commands:
       - Checks if device's lastContactTime is newer than command_sent_at
       - If newer, marks as success
       - If timeout exceeded, marks as timeout
    4. Updates operation counts

    Args:
        operation_id: Optional operation ID to check

    Returns:
        dict with counts of updated commands
    """
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    pending_commands = get_pending_commands(operation_id, include_extended=True)

    if not pending_commands:
        return {'checked': 0, 'success': 0, 'timeout': 0, 'up_to_date': 0}

    print(f"[{ts}] [TRACKER] Checking {len(pending_commands)} pending commands")

    success_count = 0
    timeout_count = 0
    failed_count = 0
    up_to_date_count = 0
    extended_count = 0
    operations_to_update = set()

    for cmd in pending_commands:
        cmd_id = cmd['id']
        device_id = cmd['device_id']
        serial_number = cmd['serial_number']
        pre_contact = cmd['pre_command_contact']
        sent_at = cmd['command_sent_at']
        op_id = cmd['operation_id']
        label = cmd['label']
        command_type = cmd['command']
        pre_os_version = cmd.get('pre_os_version')
        target_os_version = cmd.get('target_os_version')

        operations_to_update.add(op_id)

        # Calculate time since command was sent (local time)
        sent_at_dt = datetime.strptime(sent_at, '%Y-%m-%d %H:%M:%S')
        elapsed_seconds = (datetime.now() - sent_at_dt).total_seconds()

        # Handle iOS update commands differently - use cached data
        if command_type == 'ScheduleOSUpdate' and pre_os_version:
            current_version = get_cached_os_version(serial_number)

            if current_version:
                # Check if device is now on target version
                if target_os_version and current_version == target_os_version:
                    if pre_os_version == target_os_version:
                        # Was already up to date
                        print(f"[{ts}] [TRACKER] Device {label} was already up to date ({current_version})")
                        mark_command_up_to_date(cmd_id, current_version)
                        up_to_date_count += 1
                    else:
                        # Successfully updated
                        print(f"[{ts}] [TRACKER] Device {label} updated: {pre_os_version} -> {current_version}")
                        mark_update_success(cmd_id, current_version)
                        success_count += 1
                    continue

                # Check if version changed at all (even if not to target)
                if current_version != pre_os_version:
                    print(f"[{ts}] [TRACKER] Device {label} version changed: {pre_os_version} -> {current_version}")
                    mark_update_success(cmd_id, current_version)
                    success_count += 1
                    continue

            # Check if device has been offline too long
            if is_device_offline(serial_number, EXTENDED_PENDING_THRESHOLD_HOURS):
                if cmd.get('status') != 'extended_pending':
                    print(f"[{ts}] [TRACKER] Device {label} offline - marking extended pending")
                    mark_command_extended_pending(cmd_id)
                    extended_count += 1
                continue

            # Check for update command timeout (longer than regular commands)
            if elapsed_seconds > UPDATE_COMMAND_TIMEOUT_SECONDS:
                print(f"[{ts}] [TRACKER] Device {label} update timed out after {int(elapsed_seconds/3600)}h")
                mark_command_timeout(cmd_id)
                timeout_count += 1
            continue

        # Standard command handling (non-update commands)
        # Convert sent_at to UTC for comparison with JAMF timestamps
        sent_at_utc = local_to_utc(sent_at_dt)

        # Method 1: Check JAMF Management History for command status
        # This is the most reliable method - JAMF directly tracks command acknowledgment
        try:
            history_status = get_command_status_from_history(device_id, command_type, sent_at)
            if history_status.get('status') == 'completed':
                completed_at = history_status.get('completed_at', 'unknown')
                print(f"[{ts}] [TRACKER] Device {label} command COMPLETED (JAMF history confirmed at {completed_at})")
                mark_command_success(cmd_id, completed_at)
                success_count += 1
                continue
            elif history_status.get('status') == 'failed':
                error = history_status.get('error', 'Command failed')
                print(f"[{ts}] [TRACKER] Device {label} command FAILED in JAMF: {error}")
                mark_command_failed(cmd_id, error)
                failed_count += 1
                continue
            # If 'pending' or 'not_found', fall through to timestamp methods
        except Exception as e:
            print(f"[{ts}] [TRACKER] Could not check history for {label}: {e}")

        # Method 2 & 3: Fallback - Compare inventory timestamps
        current_contact = get_device_last_contact(device_id)

        # Debug: Log first device's timestamps for debugging
        if cmd == pending_commands[0]:
            print(f"[{ts}] [TRACKER-DEBUG] {label}: pre={pre_contact}, current={current_contact}, sent_at_utc={sent_at_utc}")

        if current_contact:
            # Parse timestamps to UTC for proper comparison
            current_utc = parse_jamf_timestamp(current_contact)
            pre_utc = parse_jamf_timestamp(pre_contact) if pre_contact else None

            if current_utc:
                # Method 2: Compare current contact with pre-command contact
                if pre_utc:
                    if current_utc > pre_utc:
                        print(f"[{ts}] [TRACKER] Device {label} came back online (contact newer than pre-command)")
                        mark_command_success(cmd_id, current_contact)
                        success_count += 1
                        continue

                # Method 3: Compare current contact with when command was sent
                if current_utc > sent_at_utc:
                    print(f"[{ts}] [TRACKER] Device {label} came back online (contact after command sent)")
                    mark_command_success(cmd_id, current_contact)
                    success_count += 1
                    continue

        # Check for timeout
        if elapsed_seconds > COMMAND_TIMEOUT_SECONDS:
            print(f"[{ts}] [TRACKER] Device {label} timed out after {int(elapsed_seconds)}s")
            mark_command_timeout(cmd_id)
            timeout_count += 1

    # Update operation counts
    for op_id in operations_to_update:
        update_operation_counts(op_id)

    result = {
        'checked': len(pending_commands),
        'success': success_count,
        'timeout': timeout_count,
        'failed': failed_count,
        'up_to_date': up_to_date_count,
        'extended_pending': extended_count
    }

    print(f"[{ts}] [TRACKER] Results: {result}")
    return result


def get_active_operations():
    """Get all operations that are not yet complete.

    Returns:
        list of operation IDs
    """
    with db_lock:
        conn = get_db()
        cursor = conn.cursor()

        cursor.execute('''
            SELECT operation_id FROM bulk_operations WHERE is_complete = 0
        ''')
        operations = [row[0] for row in cursor.fetchall()]

        conn.close()

    return operations
