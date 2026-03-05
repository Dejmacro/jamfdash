# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**JAMF Dashboard (jamfdash)** - A monitoring, management, and gamification dashboard for an iPad fleet managed via JAMF Pro. Trolley names, colors, and device assignments are fully data-driven from an external config file.

## Device Management

**`devices.json` is the SINGLE SOURCE OF TRUTH for device-to-trolley mappings.**

The config file format (see `devices.example.json`):
```json
{
  "trolleys": {
    "TrolleyName": { "color": "#hex", "order": 1 },
    "Spare": { "color": "#hex", "order": 99, "exclude_from_gamification": true }
  },
  "devices": {
    "SERIAL": { "trolley": "TrolleyName", "label": "Display Name", "libcode": "ASSET_CODE" }
  }
}
```

To add/modify devices:
1. Edit `devices.json` (mounted at `/data/devices.json` in Docker)
2. Restart the server/Docker container
3. Frontend automatically fetches updated data via `/api/config`

DO NOT hardcode trolley names, colors, or device data anywhere in the code. Everything derives from the config file.

## Running the Application

### Local Development
```bash
# Copy and configure
cp devices.example.json data/devices.json  # Edit with your devices
cp .env.example .env                        # Edit with your JAMF credentials

python3 app.py
```
Server runs at http://localhost:8080/jamfdash.html

### Docker Deployment
```bash
docker compose up -d
```

### Required Environment Variables
Copy `.env.example` to `.env` and configure:
- `JAMF_URL` - Your JAMF Pro instance URL
- `JAMF_CLIENT_ID` / `JAMF_CLIENT_SECRET` - API credentials
- `ADMIN_PASSWORD` - Password for protected MDM commands
- `DEVICES_FILE` - Path to devices.json (default: `/data/devices.json`)
- `DASHBOARD_URL` - Your dashboard URL (used in email digest links)
- `RESEND_API_KEY` - For email digest functionality (optional)
- `DIGEST_RECIPIENTS` - Comma-separated email list (optional)
- `SCHEDULER_ENABLED` - Enable background scheduler (default: true)
- `SCHOOL_START_HOUR` / `SCHOOL_END_HOUR` - School hours (default: 7-16)

## Architecture

### Module Structure

```
jamfdash/
├── app.py                  # Entry point - starts server + scheduler
├── config.py               # Environment vars, constants, protected commands
├── database.py             # DB init, schema, connection helper, db_lock
├── devices.py              # JSON config loader - exports TROLLEY_DATA, TROLLEY_CONFIG, helpers
├── devices.example.json    # Example device config (checked into repo)
├── shared.js               # Frontend config loader + trolley helpers
├── jamf_client.py          # JAMF API: OAuth, MDM commands, Managed Updates
├── analytics.py            # iOS release fetching, OS version stats, fleet stats
├── gamification.py         # Points, streaks, achievements, fleet readiness
├── bulk_operations.py      # Bulk command execution and tracking
├── command_tracker.py      # Command outcome verification
├── scheduler.py            # Background tasks (battery poll, cache refresh)
├── digest.py               # Email digest HTML generation + sending
├── wallpaper_generator.py  # Per-device wallpaper generation (Pillow)
├── server.py               # ProxyHandler HTTP class + all route handling
├── jamfdash.html           # Main dashboard frontend
├── analytics.html          # Fleet analytics frontend
├── bulk.html               # Bulk operations frontend
├── digest.html             # Email digest preview
├── docker-compose.yml      # Docker deployment configuration
├── Dockerfile              # Container build definition
└── .env.example            # Environment variable template
```

### Key Design Principle: No Hardcoded Trolleys

The entire UI is data-driven. Adding a new trolley requires ONLY editing `devices.json`:
- **Backend**: `devices.py` provides `get_trolley_names()`, `get_gamification_trolleys()`, `get_trolley_color()`, `get_trolley_device_count()` — all derived from config
- **Frontend**: `shared.js` provides equivalent JS helpers. All HTML pages load config via `/api/config` and generate trolley UI dynamically
- **CSS**: Trolley colors are injected as CSS custom properties by `injectTrolleyCSS()` — no static `--trolley-*` vars

### JAMF API Strategy

**Rate Limiting**: 200ms delay between sequential API calls to avoid throttling.

**API Selection by Command Type:**
| API | Commands |
|-----|----------|
| Jamf Pro v2 (`/api/v2/mdm/commands`) | RestartDevice, ShutDownDevice, DeviceLock, EraseDevice, ClearPasscode, EnableLostMode, DisableLostMode, PlayLostModeSound, DeviceInformation, SetTimeZone (SETTINGS) |
| Managed Software Updates (`/api/v1/managed-software-updates/plans`) | ScheduleOSUpdate (iOS updates) |
| Classic API (`/JSSResource/...`) | BlankPush, Wallpaper, device detail fetching |

**Caching Strategy:**
- Device info (OS version, battery, last contact) cached in `device_info_cache` table
- Cache populated by scheduler every 15 min during school hours
- Page loads NEVER trigger API calls - always use cached data
- Manual "Sync" button or scheduler refreshes cache in background

### Database Schema

SQLite database at `/data/jamfdash.db`

**Key Tables:**
- `device_info_cache` - Cached device info (OS, battery, last contact)
- `bulk_operations` - Tracks bulk command operations
- `device_commands` - Per-device command tracking with outcomes
- `daily_readiness` - Daily trolley readiness snapshots
- `battery_readings` - Historical battery levels
- `usage_sessions` - Device usage session tracking
- `trolley_points`, `trolley_streaks`, `achievements` - Gamification

### API Endpoints

**Configuration:**
- `GET /api/config` - Returns trolley config, device data, JAMF URL, dashboard URL
- `GET /api/devices` - Returns TROLLEY_DATA (backward compat)

**Commands:**
- `POST /api/command` - Single device MDM command
- `POST /api/command/bulk` - Bulk MDM command to trolley
- `POST /api/command/update` - Single device iOS update
- `POST /api/command/bulk-update` - Bulk iOS update with version type
- `POST /api/command/device-wallpapers` - Deploy per-device wallpapers
- `GET /api/command/status/{id}` - Bulk operation status
- `GET /api/command/history` - Recent operations
- `GET /api/command/stats` - Command statistics
- `POST /api/command/clear-pending|failed|timeout` - Clear commands

**Analytics:**
- `GET /api/analytics/readiness` - Fleet readiness (from cache)
- `GET /api/analytics/os-versions` - OS version distribution (from cache)
- `GET /api/analytics/cache-status` - Cache freshness info
- `POST /api/analytics/refresh-ios-versions` - Trigger background cache refresh
- `GET /api/analytics/trends|heatmap|usage` - Usage analytics

**Gamification:**
- `GET /api/gamification/leaderboard|streaks|achievements|challenges|badges`

**Digest:**
- `GET /api/digest/preview` - Preview email
- `GET /api/digest/send` - Send digest email

### Security

**Protected Commands** (require `ADMIN_PASSWORD`):
- EraseDevice, DeviceWipe, RestartDevice, ShutDownDevice
- DeviceLock, ClearPasscode, EnableLostMode, DisableLostMode
- PlayLostModeSound, ScheduleOSUpdate, BlankPush, SetTimeZone, Wallpaper

Password sent via `X-Admin-Password` header.

**Security Headers** (all responses):
- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: DENY`
- `X-XSS-Protection: 1; mode=block`
- `Referrer-Policy: strict-origin-when-cross-origin`
- `Content-Security-Policy`: restricts scripts/styles to self, blocks framing

## Key Configuration Values

- Battery readiness threshold: 30%
- OAuth token cache: 30 minutes with 60-second refresh buffer
- Device cache refresh: Every 15 min during school hours (scheduler)
- Command timeout: 10 minutes (600 seconds)
- Data retention: 90 days
