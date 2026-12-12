// Pure formatting and parsing helpers shared by every tab (no DOM access at import time).

/**
 * Get temperature from input
 * @param {number} temp Temperature in 1/100 °C
 * @returns {number} temperature in °C, null if temp is not a number
 */
export function getTemp(temp) {
    return typeof temp === "number" ? temp / 100 : null;
}

/**
 * Get rounded temperature from input
 * @param {number} temp Temperature in 1/100 °C
 * @returns {number} Rounded temperature in °C, null if temp is not a number
 */
export function getTempRounded(temp) {
    return typeof temp === "number" ? Math.round(temp / 100) : null;
}

export function formatServiceTempValue(temp) {
    return Number.isFinite(Number(temp)) ? `${Math.round(Number(temp))}°C` : "--";
}

/**
 * Calculate the percentage between two numbers
 * @param {number} layer
 * @param {number} total
 * @returns {number} percentage
 */
function getPercentage(progress) {
    return Math.round(progress);
}

/**
 * Normalize a time value in seconds for display.
 * @param {number|string|null|undefined} value
 * @returns {number|null} Whole seconds, or null when the input is not usable
 */
function normalizeTimeSeconds(value) {
    if (typeof value === "number") {
        return Number.isFinite(value) && value >= 0 ? Math.floor(value) : null;
    }
    if (typeof value === "string") {
        const trimmed = value.trim();
        if (!trimmed) {
            return null;
        }
        const parsed = Number(trimmed);
        return Number.isFinite(parsed) && parsed >= 0 ? Math.floor(parsed) : null;
    }
    return null;
}

/**
 * Convert time in seconds to hours, minutes, and seconds format
 * @param {number} totalseconds
 * @returns {string|null} Formatted time string, or null when the input is invalid
 */
export function getTime(totalseconds) {
    const total = normalizeTimeSeconds(totalseconds);
    if (total === null) {
        return null;
    }

    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const seconds = total % 60;

    const timeString =
        `${hours.toString().padStart(2, "0")}:` +
        `${minutes.toString().padStart(2, "0")}:` +
        `${seconds.toString().padStart(2, "0")}`;

    return timeString;
}

/**
 * Convert bytes to a human readable string.
 * @param {number} bytes
 * @returns {string}
 */
export function formatBytes(bytes) {
    if (!bytes) {
        return "0 B";
    }
    const units = ["B", "KB", "MB", "GB", "TB"];
    let size = bytes;
    let unit = 0;
    while (size >= 1024 && unit < units.length - 1) {
        size /= 1024;
        unit++;
    }
    const precision = size >= 10 || unit === 0 ? 0 : 1;
    return `${size.toFixed(precision)} ${units[unit]}`;
}

// Message for a failed fetch(): the server's JSON `error` field, else the HTTP status
// code. Never the response's statusText: it is always empty over HTTP/2 (RFC 9113 has
// no reason phrase), which is how "HTTP Error 401: " ended up telling the user nothing.
export function httpErrorMessage(resp, data) {
    const error = data && typeof data === "object" ? data.error : null;
    return error ? String(error) : `HTTP ${resp.status}`;
}

/**
 * Escape a string for safe insertion into HTML to prevent XSS.
 * @param {string} str
 * @returns {string} HTML-escaped string
 */
/**
 * Wrap a polling callback so it does nothing while the browser tab is hidden (T-05.2-04).
 * A background tab used to keep about one request a second going to the Pi indefinitely.
 */
export function whenVisible(fn) {
    return function () {
        if (document.hidden) return undefined;
        return fn.apply(this, arguments);
    };
}

/**
 * Whether the temperature chart needs rebuilding: a new newest sample (compared by identity:
 * once the buffer is full its length stays the same), another time window, or 30 s passed
 * so old points still leave the window (T-05.2-04).
 */
export function tempChartNeedsRedraw(rendered, latest, windowSec, now) {
    return latest !== rendered.latest || windowSec !== rendered.windowSec || now - rendered.at >= 30000;
}

// Escapes all five HTML-significant characters. Serialising a text node through innerHTML
// (the previous approach) never escapes quotes, so values placed in quoted attributes could
// break out of them (SEC-01).
const HTML_ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, (ch) => HTML_ESCAPES[ch]);
}

/**
 * Milliseconds a 503's Retry-After header asks the page to wait (capped at 5 minutes), or 0.
 */
export function retryAfterMs(status, header) {
    if (status !== 503 || !header) return 0;
    const seconds = Number(header);
    return Number.isFinite(seconds) && seconds > 0 ? Math.min(seconds, 300) * 1000 : 0;
}

export function formatDuration(sec) {
    if (!sec) return "-";
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    return h > 0 ? `${h}h ${m}m` : m > 0 ? `${m}m ${s}s` : `${s}s`;
}

/**
 * Timelapse — list + player layout
 */
export function formatSize(bytes) {
    if (!bytes) return "-";
    const mb = bytes / (1024 * 1024);
    return mb >= 1 ? `${mb.toFixed(1)} MB` : `${(bytes / 1024).toFixed(0)} KB`;
}
