# JAMF Dashboard

A monitoring, management, and gamification dashboard for iPad fleets managed via JAMF Pro.

## Features

- **Device Monitoring** - Real-time battery levels, OS versions, and last contact times
- **Bulk MDM Commands** - Send commands to entire trolleys or the full fleet
- **Fleet Analytics** - OS version distribution, readiness trends, usage tracking
- **Gamification** - Points, streaks, and achievements for trolley readiness
- **Per-Device Wallpapers** - Auto-generated wallpapers with device labels and barcodes
- **Email Digests** - Daily reports with action items and fleet status
- **Fully Data-Driven** - Add trolleys and devices via a single config file

## Quick Start

### 1. Configure Devices

Copy the example config and add your devices:

```bash
mkdir -p data
cp devices.example.json data/devices.json
```

Edit `data/devices.json` with your trolley names and device serial numbers:

```json
{
  "trolleys": {
    "Lab A": { "color": "#ff4757", "order": 1 },
    "Lab B": { "color": "#2ed573", "order": 2 },
    "Spare": { "color": "#a55eea", "order": 3, "exclude_from_gamification": true }
  },
  "devices": {
    "SERIAL123": { "trolley": "Lab A", "label": "Lab A 01", "libcode": "ASSET001" }
  }
}
```

### 2. Configure Environment

```bash
cp .env.example .env
```

Edit `.env` with your JAMF Pro credentials and admin password.

### 3. Run

**Docker (recommended):**
```bash
docker compose up -d
```

**Local development:**
```bash
pip install -r requirements.txt
python3 app.py
```

Open http://localhost:8080/jamfdash.html

## Pages

| URL | Description |
|-----|-------------|
| `/jamfdash.html` | Main dashboard - device grid, trolley status, quick actions |
| `/analytics.html` | Fleet analytics - OS versions, readiness, usage trends |
| `/bulk.html` | Bulk operations - send commands to trolleys or fleet |
| `/digest.html` | Email digest preview |

## Configuration

### Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `JAMF_URL` | Yes | Your JAMF Pro instance URL |
| `JAMF_CLIENT_ID` | Yes | JAMF API client ID |
| `JAMF_CLIENT_SECRET` | Yes | JAMF API client secret |
| `ADMIN_PASSWORD` | Yes | Password for protected MDM commands |
| `DEVICES_FILE` | No | Path to devices.json (default: `/data/devices.json`) |
| `DASHBOARD_URL` | No | Dashboard URL for email links |
| `RESEND_API_KEY` | No | Resend API key for email digests |
| `DIGEST_RECIPIENTS` | No | Comma-separated recipient emails |
| `SCHEDULER_ENABLED` | No | Enable background scheduler (default: `true`) |

### Device Config Format

The `devices.json` file defines your fleet:

- **trolleys**: Named groups with display color and sort order
  - `color`: Hex color used throughout the UI
  - `order`: Sort order for display
  - `exclude_from_gamification`: Set `true` for spare/pool trolleys
- **devices**: Map of serial number to device info
  - `trolley`: Must match a trolley name
  - `label`: Display name shown in the UI
  - `libcode`: Optional asset/library code (shown on wallpapers)

## Security

All MDM commands require an admin password sent via `X-Admin-Password` header. The application is designed to sit behind a reverse proxy with authentication (e.g., Cloudflare Zero Trust).

## License

MIT
