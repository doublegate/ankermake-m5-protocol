// Home tab: the printer console viewer.
import { escapeHtml, whenVisible } from "../core/util.js";

const HOME_CONSOLE_INITIAL_LIMIT = 200;
const HOME_CONSOLE_MAX_LINES = 400;
const HOME_CONSOLE_POLL_MS = 2000;

let _homeConsoleEntries = [];
let _homeConsoleLastId = 0;
let _homeConsoleLoading = false;
export let _homeConsoleInterval = null;
let _homeConsoleFilter = "all";
let _homeConsoleAutoScrollPaused = false;
let _homeConsoleClearedBeforeId = 0;
let _homeConsoleWasCleared = false;

function setHomeConsoleStatus(message) {
    const status = $("#home-console-status");
    if (status.length) {
        status.text(message);
    }
}

function getHomeConsoleVisibleEntries() {
    return _homeConsoleEntries.filter((entry) => {
        if (!entry || typeof entry.id !== "number" || entry.id <= _homeConsoleClearedBeforeId) {
            return false;
        }
        return homeConsoleMatchesFilter(entry, _homeConsoleFilter);
    });
}

function homeConsoleMatchesFilter(entry, filter) {
    if (!entry) {
        return false;
    }

    const text = String(entry.text || "").toLowerCase();
    if (filter === "all") {
        return true;
    }
    if (filter === "mqtt") {
        return text.includes("mqtt") || text.includes("mqttqueue");
    }
    if (filter === "pppp") {
        return text.includes("pppp");
    }
    if (filter === "video") {
        return (
            text.includes("video") ||
            text.includes("/ws/video") ||
            text.includes("snapshot") ||
            text.includes("jmuxer")
        );
    }
    if (filter === "upload") {
        return (
            text.includes("upload") ||
            text.includes("filetransfer") ||
            text.includes("transfer") ||
            text.includes("gcode file")
        );
    }
    if (filter === "error") {
        return (
            /^\[(e|w|!)\]/i.test(text) ||
            text.includes("error") ||
            text.includes("exception") ||
            text.includes("traceback")
        );
    }
    return true;
}

function updateHomeConsoleStatus() {
    const visibleEntries = getHomeConsoleVisibleEntries();
    const totalEntries = _homeConsoleEntries.filter(
        (entry) => entry && entry.id > _homeConsoleClearedBeforeId,
    ).length;
    const filterLabel = _homeConsoleFilter.toUpperCase();
    const scrollLabel = _homeConsoleAutoScrollPaused ? "auto-scroll paused" : "auto-scroll live";
    setHomeConsoleStatus(
        `Showing ${visibleEntries.length} of ${totalEntries} line(s) - ${filterLabel} - ${scrollLabel}`,
    );
}

function updateHomeConsoleFilterButtons() {
    $("[data-home-console-filter]").each(function () {
        const button = $(this);
        const isActive = button.data("home-console-filter") === _homeConsoleFilter;
        button.toggleClass("active", isActive);
        button.attr("aria-pressed", isActive ? "true" : "false");
    });
}

function updateHomeConsoleAutoScrollButton() {
    const button = $("#home-console-autoscroll-toggle");
    if (!button.length) {
        return;
    }
    const label = _homeConsoleAutoScrollPaused ? "Resume Auto-Scroll" : "Pause Auto-Scroll";
    const icon = _homeConsoleAutoScrollPaused ? "play-circle" : "pause-circle";
    button
        .toggleClass("btn-outline-warning", _homeConsoleAutoScrollPaused)
        .toggleClass("btn-outline-secondary", !_homeConsoleAutoScrollPaused)
        .attr("aria-pressed", _homeConsoleAutoScrollPaused ? "true" : "false")
        .html(`<i class="bi bi-${icon}"></i> ${label}`);
}

function mergeHomeConsoleEntries(entries, replace = false) {
    if (replace) {
        _homeConsoleEntries = Array.isArray(entries) ? entries.slice(-HOME_CONSOLE_MAX_LINES) : [];
    } else if (Array.isArray(entries) && entries.length) {
        _homeConsoleEntries = _homeConsoleEntries.concat(entries).slice(-HOME_CONSOLE_MAX_LINES);
    }

    if (_homeConsoleClearedBeforeId > 0) {
        _homeConsoleEntries = _homeConsoleEntries.filter(
            (entry) => entry && entry.id > _homeConsoleClearedBeforeId,
        );
    }
}

function renderHomeConsoleEntries() {
    const pre = document.getElementById("home-console-pre");
    const content = document.getElementById("home-console-content");
    if (!content) {
        return;
    }

    const wasNearBottom = !pre || pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;

    const visibleEntries = getHomeConsoleVisibleEntries();
    const totalEntries = _homeConsoleEntries.filter(
        (entry) => entry && entry.id > _homeConsoleClearedBeforeId,
    ).length;

    if (!visibleEntries.length) {
        if (_homeConsoleWasCleared && totalEntries === 0) {
            content.innerHTML = "Console cleared. New output will appear here.";
        } else if (totalEntries > 0) {
            content.innerHTML = "No console lines match the current filter.";
        } else {
            content.innerHTML = "No console output captured yet.";
        }
    } else {
        content.innerHTML = visibleEntries
            .map((entry) => escapeHtml(entry && entry.text ? entry.text : ""))
            .join("\n");
    }

    updateHomeConsoleStatus();

    if (pre && !_homeConsoleAutoScrollPaused && wasNearBottom) {
        pre.scrollTop = pre.scrollHeight;
    }
}

async function fetchHomeConsoleLogs(afterId = null, limit = HOME_CONSOLE_INITIAL_LIMIT) {
    const params = new URLSearchParams({ limit: String(limit) });
    if (afterId !== null && afterId !== undefined) {
        params.set("after", String(afterId));
    }
    const resp = await fetch(`/api/console/logs?${params.toString()}`);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
        throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
}

async function loadHomeConsoleHistory() {
    if (_homeConsoleLoading) {
        return;
    }
    _homeConsoleLoading = true;
    try {
        const data = await fetchHomeConsoleLogs(null, HOME_CONSOLE_INITIAL_LIMIT);
        mergeHomeConsoleEntries(data.entries || [], true);
        _homeConsoleLastId = data.last_id || 0;
        renderHomeConsoleEntries();
    } catch (err) {
        setHomeConsoleStatus(`Console viewer error: ${err.message}`);
    } finally {
        _homeConsoleLoading = false;
    }
}

export async function pollHomeConsoleUpdates() {
    if (_homeConsoleLoading) {
        return;
    }
    _homeConsoleLoading = true;
    try {
        const data = await fetchHomeConsoleLogs(_homeConsoleLastId, HOME_CONSOLE_INITIAL_LIMIT);
        if (data.truncated) {
            mergeHomeConsoleEntries(data.entries || [], true);
            renderHomeConsoleEntries();
        } else if (Array.isArray(data.entries) && data.entries.length) {
            mergeHomeConsoleEntries(data.entries, false);
            _homeConsoleWasCleared = false;
            renderHomeConsoleEntries();
        }
        _homeConsoleLastId = data.last_id || _homeConsoleLastId;
    } catch (err) {
        setHomeConsoleStatus(`Console viewer error: ${err.message}`);
    } finally {
        _homeConsoleLoading = false;
    }
}

export function startHomeConsoleViewer() {
    if (!document.getElementById("home-console-content")) {
        return;
    }
    updateHomeConsoleFilterButtons();
    updateHomeConsoleAutoScrollButton();
    loadHomeConsoleHistory();
    if (_homeConsoleInterval) {
        return;
    }
    _homeConsoleInterval = setInterval(whenVisible(pollHomeConsoleUpdates), HOME_CONSOLE_POLL_MS);
}

export function stopHomeConsoleViewer() {
    if (_homeConsoleInterval) {
        clearInterval(_homeConsoleInterval);
        _homeConsoleInterval = null;
    }
}

export function init() {
    $(document).on("click", "#home-console-clear", function () {
        _homeConsoleClearedBeforeId = _homeConsoleLastId;
        _homeConsoleWasCleared = true;
        _homeConsoleEntries = _homeConsoleEntries.filter((entry) => entry && entry.id > _homeConsoleClearedBeforeId);
        renderHomeConsoleEntries();
    });

    $(document).on("click", "#home-console-autoscroll-toggle", function () {
        _homeConsoleAutoScrollPaused = !_homeConsoleAutoScrollPaused;
        updateHomeConsoleAutoScrollButton();
        renderHomeConsoleEntries();
    });

    $(document).on("click", "[data-home-console-filter]", function () {
        _homeConsoleFilter = String($(this).data("home-console-filter") || "all");
        updateHomeConsoleFilterButtons();
        renderHomeConsoleEntries();
    });
}
