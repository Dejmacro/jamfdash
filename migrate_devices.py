#!/usr/bin/env python3
"""
Migration script: converts old TROLLEY_DATA dict format to devices.json.

Usage:
    python3 migrate_devices.py old_devices.py > data/devices.json

Or run without args to use the default trolley config:
    python3 migrate_devices.py
"""

import json
import sys
import os


def migrate():
    """Generate devices.json from the old devices.py TROLLEY_DATA format."""

    # Default trolley config - customize colors/order as needed
    trolley_config = {
        "Red": {"color": "#ff4757", "order": 1},
        "Yellow": {"color": "#ffc107", "order": 2},
        "Green": {"color": "#2ed573", "order": 3},
        "Blue": {"color": "#3b82f6", "order": 4},
        "Spare": {"color": "#a55eea", "order": 5, "exclude_from_gamification": True}
    }

    # Try to import old devices.py
    if len(sys.argv) > 1:
        # Load from specified file
        import importlib.util
        spec = importlib.util.spec_from_file_location("old_devices", sys.argv[1])
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        trolley_data = mod.TROLLEY_DATA
    else:
        # Try importing from current directory
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        try:
            from devices import TROLLEY_DATA
            trolley_data = TROLLEY_DATA
        except (ImportError, SystemExit):
            print("Usage: python3 migrate_devices.py [path/to/old_devices.py]", file=sys.stderr)
            sys.exit(1)

    # Auto-detect trolleys from data
    seen_trolleys = set()
    for info in trolley_data.values():
        seen_trolleys.add(info.get('trolley', 'Unknown'))

    # Add any trolleys found in data but not in config
    for trolley in seen_trolleys:
        if trolley not in trolley_config:
            trolley_config[trolley] = {
                "color": "#6b7280",
                "order": len(trolley_config) + 1
            }

    output = {
        "trolleys": trolley_config,
        "devices": trolley_data
    }

    print(json.dumps(output, indent=2))


if __name__ == '__main__':
    migrate()
