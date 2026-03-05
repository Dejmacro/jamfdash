"""
Device mapping module for JAMF Dashboard.
Loads device-to-trolley mappings from external JSON config file.

The config file (devices.json) is the SINGLE SOURCE OF TRUTH for all device data.
See devices.example.json for the expected format.
"""

import json
import os
import sys

# Path to device config file - override with DEVICES_FILE env var
DEVICES_FILE = os.environ.get('DEVICES_FILE', '/data/devices.json')

# Loaded config data
TROLLEY_CONFIG = {}
TROLLEY_DATA = {}


def _load_config():
    """Load device config from JSON file. Exits if file not found."""
    global TROLLEY_CONFIG, TROLLEY_DATA

    if not os.path.exists(DEVICES_FILE):
        print(f"[FATAL] Device config file not found: {DEVICES_FILE}")
        print(f"[FATAL] Copy devices.example.json to {DEVICES_FILE} and add your devices.")
        print(f"[FATAL] Or set DEVICES_FILE env var to point to your config file.")
        sys.exit(1)

    try:
        with open(DEVICES_FILE, 'r') as f:
            config = json.load(f)
    except json.JSONDecodeError as e:
        print(f"[FATAL] Invalid JSON in {DEVICES_FILE}: {e}")
        sys.exit(1)

    # Load trolley config
    TROLLEY_CONFIG = config.get('trolleys', {})
    if not TROLLEY_CONFIG:
        print(f"[FATAL] No trolleys defined in {DEVICES_FILE}")
        sys.exit(1)

    # Load device data
    TROLLEY_DATA = config.get('devices', {})
    if not TROLLEY_DATA:
        print(f"[WARN] No devices defined in {DEVICES_FILE}")

    # Validate all devices reference valid trolleys
    valid_trolleys = set(TROLLEY_CONFIG.keys())
    for serial, info in TROLLEY_DATA.items():
        trolley = info.get('trolley')
        if trolley not in valid_trolleys:
            print(f"[WARN] Device {serial} references unknown trolley '{trolley}'")

    print(f"[CONFIG] Loaded {len(TROLLEY_DATA)} devices across {len(TROLLEY_CONFIG)} trolleys from {DEVICES_FILE}")


def get_trolley_names():
    """Get ordered list of all trolley names."""
    return sorted(TROLLEY_CONFIG.keys(), key=lambda t: TROLLEY_CONFIG[t].get('order', 999))


def get_gamification_trolleys():
    """Get trolley names that participate in gamification (excludes spare/excluded trolleys)."""
    return [t for t in get_trolley_names() if not TROLLEY_CONFIG[t].get('exclude_from_gamification', False)]


def get_trolley_color(trolley_name):
    """Get the hex color for a trolley."""
    return TROLLEY_CONFIG.get(trolley_name, {}).get('color', '#6b7280')


def get_trolley_device_count(trolley_name):
    """Get the number of devices in a trolley."""
    return sum(1 for info in TROLLEY_DATA.values() if info.get('trolley') == trolley_name)


def get_trolley_serials(trolley_name):
    """Get all serial numbers for a specific trolley."""
    if trolley_name == 'all':
        return TROLLEY_DATA
    return {
        serial: info for serial, info in TROLLEY_DATA.items()
        if info.get('trolley') == trolley_name
    }


# Load config on module import
_load_config()
