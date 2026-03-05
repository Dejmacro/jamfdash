"""
Database module for JAMF Dashboard.
Handles SQLite database initialization and connection management.
"""

import sqlite3
from threading import Lock

from config import DB_PATH

# Thread-safe database access
db_lock = Lock()


def get_db():
    """Get a database connection."""
    return sqlite3.connect(DB_PATH)


def init_db():
    """Initialize the SQLite database with gamification tables."""
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()

        # Daily snapshots for trend tracking
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS daily_readiness (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                trolley TEXT NOT NULL,
                ready_count INTEGER DEFAULT 0,
                total_count INTEGER DEFAULT 25,
                avg_battery REAL DEFAULT 0,
                total_usage_minutes INTEGER DEFAULT 0,
                snapshot_time TEXT,
                UNIQUE(date, trolley)
            )
        ''')

        # Points ledger
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS trolley_points (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trolley TEXT NOT NULL,
                points INTEGER NOT NULL,
                reason TEXT,
                date TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Streak tracking
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS trolley_streaks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trolley TEXT UNIQUE NOT NULL,
                current_streak INTEGER DEFAULT 0,
                longest_streak INTEGER DEFAULT 0,
                last_ready_date TEXT,
                streak_started TEXT
            )
        ''')

        # Initialize streaks for each gamification trolley
        from devices import get_gamification_trolleys
        for trolley in get_gamification_trolleys():
            cursor.execute('''
                INSERT OR IGNORE INTO trolley_streaks (trolley, current_streak, longest_streak)
                VALUES (?, 0, 0)
            ''', (trolley,))

        # Achievements/Badges
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS achievements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trolley TEXT NOT NULL,
                achievement_type TEXT NOT NULL,
                achievement_code TEXT NOT NULL,
                achievement_name TEXT NOT NULL,
                description TEXT,
                earned_date TEXT NOT NULL,
                metadata TEXT,
                UNIQUE(trolley, achievement_code, earned_date)
            )
        ''')

        # Campus challenges
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS campus_challenges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                challenge_code TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                description TEXT,
                target_value REAL NOT NULL,
                current_value REAL DEFAULT 0,
                start_date TEXT NOT NULL,
                end_date TEXT,
                is_completed INTEGER DEFAULT 0
            )
        ''')

        # Device daily stats for usage tracking
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS device_daily_stats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                device_id INTEGER NOT NULL,
                serial_number TEXT NOT NULL,
                total_usage_minutes INTEGER DEFAULT 0,
                sessions_count INTEGER DEFAULT 0,
                UNIQUE(date, device_id)
            )
        ''')

        # Battery readings table (for usage tracking)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS battery_readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id INTEGER NOT NULL,
                serial_number TEXT NOT NULL,
                battery_level INTEGER,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Usage sessions table - tracks when device is off charger
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS usage_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id INTEGER NOT NULL,
                serial_number TEXT NOT NULL,
                start_time DATETIME NOT NULL,
                end_time DATETIME,
                start_battery INTEGER,
                end_battery INTEGER,
                is_active INTEGER DEFAULT 1
            )
        ''')

        # Bulk operations table - tracks fleet-wide command operations
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS bulk_operations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operation_id TEXT UNIQUE NOT NULL,
                command TEXT NOT NULL,
                target TEXT NOT NULL,
                device_count INTEGER NOT NULL,
                success_count INTEGER DEFAULT 0,
                pending_count INTEGER DEFAULT 0,
                timeout_count INTEGER DEFAULT 0,
                failed_count INTEGER DEFAULT 0,
                started_at TEXT DEFAULT CURRENT_TIMESTAMP,
                completed_at TEXT,
                is_complete INTEGER DEFAULT 0
            )
        ''')

        # Per-device command tracking for outcome verification
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS device_commands (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operation_id TEXT NOT NULL,
                device_id INTEGER NOT NULL,
                serial_number TEXT NOT NULL,
                label TEXT,
                command TEXT NOT NULL,
                command_sent_at TEXT NOT NULL,
                pre_command_contact TEXT,
                post_command_contact TEXT,
                pre_os_version TEXT,
                target_os_version TEXT,
                post_os_version TEXT,
                status TEXT DEFAULT 'sending',
                outcome_detected_at TEXT,
                response_time_seconds INTEGER,
                error_message TEXT,
                FOREIGN KEY (operation_id) REFERENCES bulk_operations(operation_id)
            )
        ''')

        # Add OS version columns if they don't exist (migration for existing DBs)
        try:
            cursor.execute('ALTER TABLE device_commands ADD COLUMN pre_os_version TEXT')
        except sqlite3.OperationalError:
            pass  # Column already exists
        try:
            cursor.execute('ALTER TABLE device_commands ADD COLUMN target_os_version TEXT')
        except sqlite3.OperationalError:
            pass
        try:
            cursor.execute('ALTER TABLE device_commands ADD COLUMN post_os_version TEXT')
        except sqlite3.OperationalError:
            pass

        # Add up_to_date count to bulk_operations if not exists
        try:
            cursor.execute('ALTER TABLE bulk_operations ADD COLUMN up_to_date_count INTEGER DEFAULT 0')
        except sqlite3.OperationalError:
            pass

        # Device info cache - stores OS version, battery, last contact (refreshed periodically)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS device_info_cache (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id INTEGER UNIQUE NOT NULL,
                serial_number TEXT NOT NULL,
                name TEXT,
                os_version TEXT,
                battery_level INTEGER,
                last_inventory_update TEXT,
                model TEXT,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Create indexes for performance
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_device_cache_serial ON device_info_cache(serial_number)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_readiness_date ON daily_readiness(date)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_points_date ON trolley_points(date)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_points_trolley ON trolley_points(trolley)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_achievements_trolley ON achievements(trolley)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_device_stats_date ON device_daily_stats(date)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_readings_device ON battery_readings(device_id, timestamp)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_readings_time ON battery_readings(timestamp)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_sessions_device ON usage_sessions(device_id, start_time)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_sessions_active ON usage_sessions(is_active)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_bulk_ops_time ON bulk_operations(started_at)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_device_cmd_operation ON device_commands(operation_id)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_device_cmd_status ON device_commands(status)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_device_cmd_serial ON device_commands(serial_number)')

        conn.commit()
        conn.close()
        print("[DB] Database initialized")
