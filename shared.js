/**
 * Shared configuration and utilities for JAMF Dashboard.
 * Loads trolley config from /api/config and provides helper functions.
 */

// Global config state
let _config = null;
let _configPromise = null;

/**
 * Load configuration from the server. Caches the result.
 * @returns {Promise<Object>} The config object with trolleys, devices, jamf_url, dashboard_url
 */
async function loadConfig() {
    if (_config) return _config;
    if (_configPromise) return _configPromise;

    _configPromise = fetch('/api/config')
        .then(r => {
            if (!r.ok) throw new Error(`Config fetch failed: ${r.status}`);
            return r.json();
        })
        .then(data => {
            _config = data;
            return data;
        });

    return _configPromise;
}

/**
 * Get the loaded config synchronously. Must call loadConfig() first.
 */
function getConfig() {
    return _config;
}

/**
 * Get ordered array of trolley names.
 */
function getTrolleyNames() {
    if (!_config) return [];
    return Object.keys(_config.trolleys)
        .sort((a, b) => (_config.trolleys[a].order || 999) - (_config.trolleys[b].order || 999));
}

/**
 * Get trolley names that participate in gamification.
 */
function getGamificationTrolleys() {
    return getTrolleyNames().filter(t => !_config.trolleys[t].exclude_from_gamification);
}

/**
 * Get the hex color for a trolley.
 */
function getTrolleyColor(name) {
    if (!_config || !_config.trolleys[name]) return '#6b7280';
    return _config.trolleys[name].color;
}

/**
 * Get a CSS glow/shadow color for a trolley (same color with alpha).
 */
function getTrolleyGlow(name, alpha) {
    alpha = alpha || 0.4;
    const hex = getTrolleyColor(name).replace('#', '');
    const r = parseInt(hex.substring(0, 2), 16);
    const g = parseInt(hex.substring(2, 4), 16);
    const b = parseInt(hex.substring(4, 6), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

/**
 * Get device count for a trolley.
 */
function getTrolleyDeviceCount(name) {
    if (!_config || !_config.trolleys[name]) return 0;
    return _config.trolleys[name].device_count || 0;
}

/**
 * Get total fleet device count.
 */
function getTotalDeviceCount() {
    if (!_config) return 0;
    return Object.values(_config.trolleys).reduce((sum, t) => sum + (t.device_count || 0), 0);
}

/**
 * Get device info by serial number.
 */
function getDeviceInfo(serial) {
    if (!_config || !_config.devices) return null;
    return _config.devices[serial] || null;
}

/**
 * Get all device serials for a trolley (or all if 'all').
 */
function getTrolleySerials(trolleyName) {
    if (!_config || !_config.devices) return [];
    if (trolleyName === 'all') return Object.keys(_config.devices);
    return Object.entries(_config.devices)
        .filter(([_, info]) => info.trolley === trolleyName)
        .map(([serial]) => serial);
}

/**
 * Inject trolley CSS custom properties and class rules into the document.
 * Creates --trolley-{name} color vars and .trolley-{name} classes.
 */
function injectTrolleyCSS() {
    if (!_config) return;

    const trolleys = getTrolleyNames();
    let css = ':root {\n';

    trolleys.forEach(name => {
        const color = getTrolleyColor(name);
        const key = name.toLowerCase().replace(/\s+/g, '-');
        css += `  --trolley-${key}: ${color};\n`;
    });
    css += '}\n\n';

    // Generate utility classes for each trolley
    trolleys.forEach(name => {
        const color = getTrolleyColor(name);
        const key = name.toLowerCase().replace(/\s+/g, '-');
        css += `.trolley-color-${key} { color: ${color}; }\n`;
        css += `.trolley-bg-${key} { background-color: ${color}; }\n`;
        css += `.trolley-border-${key} { border-color: ${color}; }\n`;
        css += `.trolley-glow-${key} { box-shadow: 0 0 15px ${getTrolleyGlow(name, 0.3)}; }\n`;
    });

    const style = document.createElement('style');
    style.id = 'trolley-dynamic-css';
    style.textContent = css;
    document.head.appendChild(style);
}

/**
 * Get the JAMF Pro URL from config.
 */
function getJamfUrl() {
    return _config ? _config.jamf_url : '';
}

/**
 * Get the dashboard URL from config.
 */
function getDashboardUrl() {
    return _config ? _config.dashboard_url : '';
}
