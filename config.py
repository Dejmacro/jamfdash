"""
Configuration module for JAMF Dashboard.
Loads environment variables and defines constants.
"""

import os

# JAMF API configuration
JAMF_URL = os.environ.get('JAMF_URL', '')
CLIENT_ID = os.environ.get('JAMF_CLIENT_ID')
CLIENT_SECRET = os.environ.get('JAMF_CLIENT_SECRET')

# Database configuration
DB_PATH = os.environ.get('DB_PATH', '/data/jamfdash.db')

# Email configuration
RESEND_API_KEY = os.environ.get('RESEND_API_KEY')
DIGEST_RECIPIENTS = [e.strip() for e in os.environ.get('DIGEST_RECIPIENTS', '').split(',') if e.strip()]
DIGEST_FROM = os.environ.get('DIGEST_FROM', 'JAMF Dashboard <digest@jamfdash.local>')

# Server configuration
PORT = int(os.environ.get('PORT', 8080))

# Dashboard URL (used in email digests, etc.)
DASHBOARD_URL = os.environ.get('DASHBOARD_URL', '')

# Security configuration
# CORS: Set to your dashboard URL (e.g., 'https://jamfdash.yourdomain.com')
# Leave empty to auto-detect from request Origin header with validation
ALLOWED_ORIGIN = os.environ.get('ALLOWED_ORIGIN', '')

# Digest email cooldown (prevent spam) - default 5 minutes
DIGEST_COOLDOWN_SECONDS = int(os.environ.get('DIGEST_COOLDOWN_SECONDS', 300))

# Admin password for destructive commands (required for erase, restart, etc.)
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD')

# Command outcome tracking settings
# 10 minutes default - accounts for device restart time + inventory sync
COMMAND_TIMEOUT_SECONDS = int(os.environ.get('COMMAND_TIMEOUT_SECONDS', 600))
COMMAND_POLL_INTERVAL_SECONDS = int(os.environ.get('COMMAND_POLL_INTERVAL_SECONDS', 30))

# Commands that require password confirmation
# These are destructive or sensitive commands
PROTECTED_COMMANDS = {
    'EraseDevice',
    'DeviceWipe',
    'RestartDevice',
    'ShutDownDevice',
    'DeviceLock',
    'ClearPasscode',
    'EnableLostMode',
    'DisableLostMode',
    'PlayLostModeSound',
    'RefreshCellularPlans',
    'SetTimeZone',
    'Wallpaper',
}

# Non-protected commands (for reference - these don't require password)
# BlankPush - just sends push notification to trigger device check-in
# DeviceInformation - just refreshes inventory

# Scheduler configuration
SCHEDULER_ENABLED = os.environ.get('SCHEDULER_ENABLED', 'true').lower() == 'true'
SCHOOL_START_HOUR = int(os.environ.get('SCHOOL_START_HOUR', 7))
SCHOOL_END_HOUR = int(os.environ.get('SCHOOL_END_HOUR', 16))
BATTERY_POLL_INTERVAL_MINUTES = int(os.environ.get('BATTERY_POLL_INTERVAL_MINUTES', 15))
DATA_RETENTION_DAYS = int(os.environ.get('DATA_RETENTION_DAYS', 90))

# Badge definitions
BADGES = {
    'iron_charge_3': {'name': 'Iron Charge I', 'description': '3-day readiness streak', 'threshold': 3},
    'iron_charge_5': {'name': 'Iron Charge II', 'description': '5-day readiness streak', 'threshold': 5},
    'iron_charge_10': {'name': 'Iron Charge III', 'description': '10-day readiness streak', 'threshold': 10},
    'iron_charge_20': {'name': 'Iron Charge IV', 'description': '20-day readiness streak', 'threshold': 20},
    'perfect_day': {'name': 'Perfect Day', 'description': '100% fleet ready', 'threshold': 1},
    'perfect_week': {'name': 'Perfect Week', 'description': '5 consecutive perfect days', 'threshold': 5},
    'workhorse': {'name': 'Workhorse', 'description': '100+ hours usage this month', 'threshold': 6000},
    'monthly_champion': {'name': 'Monthly Champion', 'description': 'Top trolley for the month', 'threshold': 1},
    'term_titan': {'name': 'Term Titan', 'description': 'Top trolley for the term', 'threshold': 1}
}
