"""
Email digest module for JAMF Dashboard.
Generates and sends daily digest emails.
"""

import json
import urllib.request
import urllib.error
from datetime import datetime

from config import RESEND_API_KEY, DIGEST_RECIPIENTS, DIGEST_FROM, DASHBOARD_URL
from devices import TROLLEY_DATA, get_trolley_names, get_trolley_color, get_trolley_device_count
from analytics import (
    get_usage_stats, get_problem_devices, get_devices_not_charging,
    get_devices_needing_attention, get_week_usage_breakdown, get_today_usage_summary
)
from gamification import get_leaderboard


def _hex_to_bg(hex_color):
    """Convert hex color to a light background tint for email tables."""
    hex_color = hex_color.lstrip('#')
    r, g, b = int(hex_color[:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16)
    return f'#{(r + 255*3) // 4:02x}{(g + 255*3) // 4:02x}{(b + 255*3) // 4:02x}'


def generate_digest_html():
    """Generate afternoon action digest email - sent at 3:30pm for end-of-day charging check."""
    today = datetime.now()

    # Get all the data we need
    today_summary = get_today_usage_summary()
    week_data = get_week_usage_breakdown()
    not_charging = get_devices_not_charging()
    needs_attention = get_devices_needing_attention()
    problems = get_problem_devices()
    leaderboard = get_leaderboard()

    # Combine action items (deduplicate by serial)
    action_items = []
    seen_serials = set()

    # Priority 1: Devices not charging
    for d in not_charging:
        if d['serial'] not in seen_serials:
            d['priority'] = 'high'
            d['issue'] = 'Not charging' if d['trend'] <= 0 else 'Low battery'
            action_items.append(d)
            seen_serials.add(d['serial'])

    # Priority 2: Devices used today with low battery
    for d in needs_attention:
        if d['serial'] not in seen_serials:
            d['priority'] = 'medium'
            d['issue'] = d.get('reason', 'Needs attention')
            action_items.append(d)
            seen_serials.add(d['serial'])

    # Priority 3: Low battery devices
    for d in problems.get('low_battery', []):
        if d['serial'] not in seen_serials:
            d['priority'] = 'low'
            d['issue'] = 'Low battery'
            action_items.append(d)
            seen_serials.add(d['serial'])

    # Sort by battery level
    action_items.sort(key=lambda x: x['battery'])

    # Build today's usage by trolley
    trolley_colors = {t: get_trolley_color(t) for t in get_trolley_names()}
    trolley_bg = {t: _hex_to_bg(get_trolley_color(t)) for t in get_trolley_names()}

    today_trolley_html = ''
    for trolley in get_trolley_names():
        data = today_summary['by_trolley'].get(trolley, {'devices': 0, 'minutes': 0})
        hours = data['minutes'] // 60
        mins = data['minutes'] % 60
        time_str = f"{hours}h {mins}m" if hours > 0 else f"{mins}m"
        today_trolley_html += f'''<td width="31%" style="padding:12px;background-color:{trolley_bg[trolley]};border-left:4px solid {trolley_colors[trolley]};text-align:center;">
<div style="font-size:24px;font-weight:bold;color:{trolley_colors[trolley]};">{data['devices']}</div>
<div style="font-size:11px;color:#374151;margin-top:2px;">{trolley} devices</div>
<div style="font-size:11px;color:#6b7280;">{time_str}</div>
</td><td width="3%"></td>'''

    # Build week grid
    current_day = today.weekday()  # 0=Mon, 4=Fri
    week_grid_html = ''
    for i, day in enumerate(week_data['days']):
        this_week = week_data['this_week'].get(i, {'minutes': 0, 'devices': 0})
        last_week = week_data['last_week'].get(i, {'minutes': 0, 'devices': 0})

        this_hrs = this_week['minutes'] // 60
        last_hrs = last_week['minutes'] // 60

        # Highlight current day
        is_today = (i == current_day)
        bg_color = '#dbeafe' if is_today else '#f8fafc'
        border = 'border:2px solid #3b82f6;' if is_today else ''

        # Comparison arrow
        if this_week['minutes'] > last_week['minutes']:
            trend = '↑'
            trend_color = '#16a34a'
        elif this_week['minutes'] < last_week['minutes']:
            trend = '↓'
            trend_color = '#dc2626'
        else:
            trend = '—'
            trend_color = '#6b7280'

        week_grid_html += f'''<td width="18%" style="padding:10px;background-color:{bg_color};text-align:center;{border}border-radius:4px;">
<div style="font-size:11px;font-weight:bold;color:#374151;">{day}</div>
<div style="font-size:18px;font-weight:bold;color:#1f2937;margin:4px 0;">{this_hrs}h</div>
<div style="font-size:10px;color:{trend_color};">{trend} {last_hrs}h last wk</div>
</td><td width="2%"></td>'''

    # Build action items section
    action_section = ''
    if action_items:
        action_rows = ''
        for item in action_items[:10]:  # Top 10 most urgent
            priority_color = '#dc2626' if item['priority'] == 'high' else '#ca8a04' if item['priority'] == 'medium' else '#6b7280'
            priority_icon = '🔴' if item['priority'] == 'high' else '🟡' if item['priority'] == 'medium' else '⚪'
            trolley_color = trolley_colors.get(item['trolley'], '#6b7280')

            action_rows += f'''<tr>
<td style="padding:10px;border-bottom:1px solid #e5e7eb;font-size:13px;">{priority_icon}</td>
<td style="padding:10px;border-bottom:1px solid #e5e7eb;font-weight:600;color:#1f2937;">{item['label']}</td>
<td style="padding:10px;border-bottom:1px solid #e5e7eb;color:{trolley_color};font-weight:500;">{item['trolley']}</td>
<td style="padding:10px;border-bottom:1px solid #e5e7eb;text-align:center;color:#dc2626;font-weight:bold;">{item['battery']}%</td>
<td style="padding:10px;border-bottom:1px solid #e5e7eb;color:{priority_color};font-size:12px;">{item['issue']}</td>
</tr>'''

        action_section = f'''<tr>
<td style="padding:20px;background-color:#fef2f2;border-bottom:1px solid #fecaca;">
<div style="font-size:14px;color:#991b1b;text-transform:uppercase;letter-spacing:1px;margin-bottom:16px;font-weight:bold;">⚠️ ACTION REQUIRED - Check These Devices</div>
<table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="font-size:13px;">
<tr style="color:#6b7280;font-size:10px;text-transform:uppercase;font-weight:bold;">
<th style="padding:8px;width:30px;"></th>
<th style="padding:8px;text-align:left;">Device</th>
<th style="padding:8px;text-align:left;">Trolley</th>
<th style="padding:8px;text-align:center;">Battery</th>
<th style="padding:8px;text-align:left;">Issue</th>
</tr>
{action_rows}
</table>
<p style="margin:12px 0 0;font-size:12px;color:#991b1b;font-style:italic;">Please check these devices are properly connected to their charging cables.</p>
</td>
</tr>'''
    else:
        action_section = '''<tr>
<td style="padding:20px;background-color:#dcfce7;border-bottom:1px solid #bbf7d0;text-align:center;">
<div style="font-size:32px;margin-bottom:8px;">✅</div>
<div style="font-size:16px;color:#166534;font-weight:bold;">All devices charging properly!</div>
<p style="margin:8px 0 0;font-size:13px;color:#15803d;">No action required - fleet is ready for tomorrow.</p>
</td>
</tr>'''

    # Calculate vs yesterday change
    vs_yesterday_devices = today_summary['vs_yesterday']['devices']
    vs_yesterday_mins = today_summary['vs_yesterday']['minutes']
    vs_devices_text = f"+{vs_yesterday_devices}" if vs_yesterday_devices > 0 else str(vs_yesterday_devices)
    vs_devices_color = '#16a34a' if vs_yesterday_devices >= 0 else '#dc2626'

    # Week totals
    this_week_total = sum(week_data['this_week'].get(i, {}).get('minutes', 0) for i in range(5))
    last_week_total = sum(week_data['last_week'].get(i, {}).get('minutes', 0) for i in range(5))
    week_change = ((this_week_total - last_week_total) / last_week_total * 100) if last_week_total > 0 else 0
    week_change_color = '#16a34a' if week_change >= 0 else '#dc2626'
    week_change_arrow = '↑' if week_change >= 0 else '↓'

    # Build leaderboard
    leaderboard_rows = ''
    medals = ['🥇', '🥈', '🥉']
    for entry in leaderboard:
        medal = medals[entry['rank'] - 1] if entry['rank'] <= 3 else ''
        trolley_color = trolley_colors.get(entry['trolley'], '#6b7280')
        streak_text = f"🔥{entry['streak']['current']}" if entry['streak']['current'] > 0 else str(entry['streak']['current'])
        leaderboard_rows += f'''<tr>
<td style="padding:10px;border-bottom:1px solid #e5e7eb;color:#1f2937;">{medal} {entry['rank']}</td>
<td style="padding:10px;border-bottom:1px solid #e5e7eb;font-weight:bold;color:{trolley_color};">{entry['trolley']}</td>
<td style="padding:10px;border-bottom:1px solid #e5e7eb;text-align:right;font-weight:600;">{entry['points']:,}</td>
<td style="padding:10px;border-bottom:1px solid #e5e7eb;text-align:center;">{streak_text}</td>
</tr>'''

    # Final HTML
    html = f'''<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
</head>
<body style="margin:0;padding:0;background-color:#e5e7eb;font-family:Arial,sans-serif;color:#1f2937;">
<table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="background-color:#e5e7eb;">
<tr>
<td style="padding:20px;">
<table role="presentation" cellspacing="0" cellpadding="0" border="0" width="600" style="margin:0 auto;background-color:#ffffff;border-radius:8px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,0.15);">

<!-- Header -->
<tr>
<td style="padding:24px;background:#0f172a;text-align:center;">
<h1 style="margin:0;color:#10b981;font-size:24px;letter-spacing:2px;font-weight:bold;">JAMF FLEET DIGEST</h1>
<p style="margin:8px 0 0;color:#cbd5e1;font-size:13px;">Afternoon Report - {today.strftime('%A, %B %d, %Y')} at {today.strftime('%H:%M')}</p>
</td>
</tr>

<!-- Action Items (TOP PRIORITY) -->
{action_section}

<!-- Today's Usage Summary -->
<tr>
<td style="padding:20px;border-bottom:1px solid #e5e7eb;">
<div style="font-size:12px;color:#374151;text-transform:uppercase;letter-spacing:1px;margin-bottom:16px;font-weight:bold;">📊 Today's Usage</div>
<table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%">
<tr>
<td width="35%" style="padding:16px;background-color:#f0fdf4;border-radius:6px;text-align:center;">
<div style="font-size:36px;font-weight:bold;color:#166534;">{today_summary['total_devices_used']}</div>
<div style="font-size:12px;color:#15803d;margin-top:4px;">Devices Used</div>
<div style="font-size:11px;color:{vs_devices_color};margin-top:2px;">{vs_devices_text} vs yesterday</div>
</td>
<td width="5%"></td>
<td width="60%">
<table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%"><tr>
{today_trolley_html}
</tr></table>
</td>
</tr>
</table>
</td>
</tr>

<!-- Week So Far -->
<tr>
<td style="padding:20px;border-bottom:1px solid #e5e7eb;">
<div style="font-size:12px;color:#374151;text-transform:uppercase;letter-spacing:1px;margin-bottom:16px;font-weight:bold;">📅 Week So Far</div>
<table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%">
<tr>{week_grid_html}</tr>
</table>
<div style="margin-top:12px;padding:10px;background-color:#f8fafc;border-radius:4px;text-align:center;">
<span style="font-size:13px;color:#374151;">Week Total: <strong>{this_week_total // 60}h {this_week_total % 60}m</strong></span>
<span style="font-size:13px;color:{week_change_color};margin-left:12px;">{week_change_arrow} {abs(week_change):.0f}% vs last week</span>
</div>
</td>
</tr>

<!-- Leaderboard -->
<tr>
<td style="padding:20px;border-bottom:1px solid #e5e7eb;">
<div style="font-size:12px;color:#374151;text-transform:uppercase;letter-spacing:1px;margin-bottom:12px;font-weight:bold;">🏆 Trolley Leaderboard</div>
<table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="font-size:14px;">
<tr style="color:#6b7280;font-size:10px;text-transform:uppercase;">
<th style="padding:8px;text-align:left;">Rank</th>
<th style="padding:8px;text-align:left;">Trolley</th>
<th style="padding:8px;text-align:right;">Points</th>
<th style="padding:8px;text-align:center;">Streak</th>
</tr>
{leaderboard_rows}
</table>
</td>
</tr>

<!-- Footer -->
<tr>
<td style="padding:20px;text-align:center;background-color:#f8fafc;">
<p style="margin:0 0 8px;font-size:12px;color:#6b7280;">Sent automatically at 3:30pm on school days</p>
<a href="{DASHBOARD_URL or '#'}" style="color:#7c3aed;text-decoration:none;font-size:13px;font-weight:bold;">View Full Dashboard →</a>
</td>
</tr>

</table>
</td>
</tr>
</table>
</body>
</html>'''

    return html


def build_usage_section_light(today):
    """Build the 24-hour usage section for digest with light theme."""
    usage = get_usage_stats(24)
    problems = get_problem_devices()

    all_trolleys = get_trolley_names()
    trolley_usage = {t: {'sessions': 0, 'minutes': 0, 'devices_used': 0} for t in all_trolleys}

    for serial, stats in usage.items():
        trolley = stats['trolley_info'].get('trolley', 'Unknown')
        if trolley in trolley_usage:
            trolley_usage[trolley]['sessions'] += stats['sessions']
            trolley_usage[trolley]['minutes'] += stats['total_minutes']
            if stats['sessions'] > 0:
                trolley_usage[trolley]['devices_used'] += 1

    # Build dynamic trolley cells
    trolley_cells = ''
    cell_width = max(15, 90 // len(all_trolleys))
    for trolley in all_trolleys:
        color = get_trolley_color(trolley)
        bg = _hex_to_bg(color)
        count = get_trolley_device_count(trolley)
        mins = int(trolley_usage[trolley]['minutes'])
        used = trolley_usage[trolley]['devices_used']
        trolley_cells += f'''<td width="{cell_width}%" style="padding:16px;background-color:{bg};border-left:4px solid {color};text-align:center;">
<div style="font-size:32px;font-weight:bold;color:{color};">{used}/{count}</div>
<div style="font-size:13px;color:#374151;margin-top:4px;font-weight:600;">{trolley} Trolley</div>
<div style="font-size:12px;color:#6b7280;">{mins} mins</div>
</td><td width="3%"></td>'''

    html = f'''<tr>
<td style="padding:20px;border-bottom:1px solid #d1d5db;">
<div style="font-size:12px;color:#374151;text-transform:uppercase;letter-spacing:1px;margin-bottom:16px;font-weight:bold;">24-Hour Usage Breakdown</div>
<table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%">
<tr>
{trolley_cells}
</tr>
</table>
</td>
</tr>'''

    # Low battery alerts
    if problems['low_battery']:
        alert_rows = ''
        for device in problems['low_battery']:
            alert_rows += f'<tr><td style="padding:10px;border-bottom:1px solid #fecaca;color:#1f2937;">{device["label"]}</td><td style="padding:10px;border-bottom:1px solid #fecaca;color:#1f2937;">{device["trolley"]}</td><td style="padding:10px;border-bottom:1px solid #fecaca;text-align:right;color:#dc2626;font-weight:bold;">{device["battery"]}%</td></tr>'
        html += f'''<tr>
<td style="padding:20px;background-color:#fef2f2;border-bottom:1px solid #d1d5db;">
<div style="font-size:12px;color:#dc2626;text-transform:uppercase;letter-spacing:1px;margin-bottom:12px;font-weight:bold;">⚠️ Low Battery Alerts</div>
<table role="presentation" cellspacing="0" cellpadding="0" border="0" width="100%" style="font-size:14px;">
<tr style="color:#4b5563;font-size:11px;text-transform:uppercase;font-weight:bold;"><th style="padding:10px;text-align:left;">Device</th><th style="padding:10px;text-align:left;">Trolley</th><th style="padding:10px;text-align:right;">Battery</th></tr>
{alert_rows}
</table>
</td>
</tr>'''

    return html


def build_usage_section(today):
    """Build the 24-hour usage section for the digest."""
    usage = get_usage_stats(24)
    problems = get_problem_devices()

    # Aggregate by trolley
    all_trolleys = get_trolley_names()
    trolley_usage = {t: {'sessions': 0, 'minutes': 0, 'devices_used': 0} for t in all_trolleys}

    for serial, stats in usage.items():
        trolley = stats['trolley_info'].get('trolley', 'Unknown')
        if trolley in trolley_usage:
            trolley_usage[trolley]['sessions'] += stats['sessions']
            trolley_usage[trolley]['minutes'] += stats['total_minutes']
            if stats['sessions'] > 0:
                trolley_usage[trolley]['devices_used'] += 1

    # Build compact HTML - dynamic trolley divs
    trolley_divs = ''
    for trolley in all_trolleys:
        color = get_trolley_color(trolley)
        count = get_trolley_device_count(trolley)
        mins = int(trolley_usage[trolley]['minutes'])
        used = trolley_usage[trolley]['devices_used']
        trolley_divs += f'<div style="flex: 1; padding: 16px; background: #1a1f28; border-left: 3px solid {color}; text-align: center;"><div style="font-size: 28px; font-weight: bold; color: {color};">{used}/{count}</div><div style="font-size: 11px; color: #5a6577; margin-top: 4px;">{trolley} Trolley</div><div style="font-size: 10px; color: #5a6577; margin-top: 2px;">{mins} mins</div></div>'

    html = f'<div style="padding: 20px; border-bottom: 1px solid #2a3342;"><h3 style="margin: 0 0 16px; color: #8a95a5; font-size: 11px; text-transform: uppercase; letter-spacing: 1px;">24-Hour Usage Breakdown</h3><div style="display: flex; gap: 12px;">{trolley_divs}</div></div>'

    # Most active devices table
    if usage:
        sorted_usage = sorted(usage.items(), key=lambda x: x[1]['total_minutes'], reverse=True)[:10]
        html += '<div style="padding: 20px; border-bottom: 1px solid #2a3342;"><h3 style="margin: 0 0 16px; color: #8a95a5; font-size: 11px; text-transform: uppercase; letter-spacing: 1px;">Most Active Devices</h3><table style="width: 100%; border-collapse: collapse; font-size: 13px;"><tr style="color: #5a6577; font-size: 10px; text-transform: uppercase;"><th style="padding: 8px; text-align: left;">Device</th><th style="padding: 8px; text-align: left;">Trolley</th><th style="padding: 8px; text-align: center;">Sessions</th><th style="padding: 8px; text-align: right;">Time</th></tr>'

        for serial, stats in sorted_usage:
            label = stats['trolley_info'].get('label', serial)
            trolley = stats['trolley_info'].get('trolley', 'Unknown')
            trolley_color = get_trolley_color(trolley)
            hours = int(stats['total_minutes'] // 60)
            mins = int(stats['total_minutes'] % 60)
            time_str = f"{hours}h {mins}m" if hours > 0 else f"{mins}m"
            html += f'<tr style="border-bottom: 1px solid #2a3342;"><td style="padding: 10px 8px; color: #e8ecf2;">{label}</td><td style="padding: 10px 8px; color: {trolley_color};">{trolley}</td><td style="padding: 10px 8px; text-align: center; color: #8a95a5;">{stats["sessions"]}</td><td style="padding: 10px 8px; text-align: right; color: #00d4ff; font-family: monospace;">{time_str}</td></tr>'

        html += '</table></div>'

    # Low battery alerts
    if problems['low_battery']:
        html += '<div style="padding: 20px; border-bottom: 1px solid #2a3342; background: #1a1210;"><h3 style="margin: 0 0 16px; color: #ff3b5c; font-size: 11px; text-transform: uppercase; letter-spacing: 1px;">&#9888; Low Battery Alerts</h3><table style="width: 100%; border-collapse: collapse; font-size: 13px;"><tr style="color: #5a6577; font-size: 10px; text-transform: uppercase;"><th style="padding: 8px; text-align: left;">Device</th><th style="padding: 8px; text-align: left;">Trolley</th><th style="padding: 8px; text-align: right;">Battery</th></tr>'

        for device in problems['low_battery']:
            html += f'<tr style="border-bottom: 1px solid #2a3342;"><td style="padding: 10px 8px; color: #e8ecf2;">{device["label"]}</td><td style="padding: 10px 8px;">{device["trolley"]}</td><td style="padding: 10px 8px; text-align: right; color: #ff3b5c; font-weight: bold;">{device["battery"]}%</td></tr>'

        html += '</table></div>'

    return html


def send_email(to_emails, subject, html_content):
    """Send email via Resend API."""
    if not RESEND_API_KEY:
        print("[EMAIL] No RESEND_API_KEY configured - skipping email")
        return False

    if not to_emails or not any(to_emails):
        print("[EMAIL] No recipients configured - skipping email")
        return False

    # Filter empty emails
    to_emails = [e.strip() for e in to_emails if e.strip()]

    url = 'https://api.resend.com/emails'
    payload = {
        'from': DIGEST_FROM,
        'to': to_emails,
        'subject': subject,
        'html': html_content
    }

    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data)
    req.add_header('Authorization', f'Bearer {RESEND_API_KEY}')
    req.add_header('Content-Type', 'application/json')

    try:
        with urllib.request.urlopen(req) as response:
            result = json.loads(response.read().decode('utf-8'))
            print(f"[EMAIL] Sent successfully: {result.get('id')}")
            return True
    except urllib.error.HTTPError as e:
        error_body = e.read().decode('utf-8')
        print(f"[EMAIL] Failed to send: {e.code} - {error_body}")
        return False
    except Exception as e:
        print(f"[EMAIL] Failed to send: {e}")
        return False


def send_digest():
    """Generate and send the daily digest email."""
    today = datetime.now()
    subject = f"JAMF Fleet Digest - {today.strftime('%A, %B %d, %Y')}"
    html = generate_digest_html()
    return send_email(DIGEST_RECIPIENTS, subject, html)
