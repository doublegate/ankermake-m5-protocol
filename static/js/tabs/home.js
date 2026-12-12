// Home tab: live printer state over the MQTT/ctrl/video/upload sockets, print and motion
// controls, runtime-state and alert polling, Z-offset and light controls.
import { apiFetch } from "../core/http.js";
import { getActivePrinterIndex, withActivePrinterQuery } from "../core/printer.js";
import { flash_message } from "../core/ui.js";
import { escapeHtml, formatBytes, getTemp, getTempRounded, getTime, retryAfterMs, whenVisible } from "../core/util.js";
import { AutoWebSocket } from "../core/websocket.js";
import { MqttMsgType } from "../core/mqtt-msg-type.js";
import { _onMqttStateChange } from "./bedlevel.js";
import { updateFilamentServiceTemps } from "./filaments.js";
import { isGCodeStorageLocked, maybeRefreshGCodeStorageAfterUnlock, updateGCodeStorageControls } from "./gcode.js";
import {
    _externalCameraPreviewEnabled,
    applyCameraRuntimeState,
    renderCameraUi,
    renderFilamentStatus,
    renderTimelapseActionCard,
    renderTimelapseControls,
    renderTimelapseRuntimeStatus,
    setExternalCameraPreviewEnabled,
} from "./home-camera.js";
import { pushTempData } from "./home-chart.js";
import {
    _homeConsoleInterval,
    pollHomeConsoleUpdates,
    startHomeConsoleViewer,
    stopHomeConsoleViewer,
} from "./home-console.js";
import { loadTimelapseSnapshots } from "./timelapse.js";

function updateFanSpeed(value) {
    const parsed = Number(value);
    const available = value !== null && value !== "" && Number.isFinite(parsed);
    const percent = available ? Math.max(0, Math.min(100, Math.round(parsed))) : 0;
    $("#fan-speed").text(available ? `${percent} %` : "– %");
    $("#fan-speed-meter-fill").css("width", `${percent}%`);
}

const PRINTER_ALERT_POLL_MS = 4000;
const PRINTER_RUNTIME_POLL_MS = 5000;

let _printerAlertLastId = 0;
let _printerAlertPollStarted = false;
let _printerRuntimeLoading = false;
// During a reconnect back-off the server answers 503 with Retry-After: no polls until then.
let _printerRuntimeRetryAt = 0;
let _printerRuntimePollInterval = null;
export const _activeStickyAlerts = new Set();

/**
 * Calculates the AnkerMake M5 Speed ratio ("X-factor")
 * @param {number} speed - The speed value in mm/s
 * @return {number} The speed factor in units of "X" (50mm/s)
 */
function getSpeedFactor(speed) {
    return `X${speed / 50}`;
}

function getFilamentStateLabel(value, progress, stepLen) {
    const parsedValue = Number(value);
    const parsedProgress = Number(progress);
    const parsedStepLen = Number(stepLen);
    const hasValue = Number.isFinite(parsedValue);
    const hasProgress = Number.isFinite(parsedProgress);
    const hasStepLen = Number.isFinite(parsedStepLen);

    if ((hasProgress && parsedProgress > 0) || (hasStepLen && parsedStepLen > 0)) {
        return "Changing";
    }
    if (hasValue && parsedValue === 0) {
        return "Loaded";
    }
    if (!hasValue) {
        return "Unknown";
    }
    return "Changing";
}

function getFilamentStateDetail(label, progress) {
    if (label !== "Changing") {
        return null;
    }
    const parsedProgress = Number(progress);
    if (Number.isFinite(parsedProgress) && parsedProgress > 0 && parsedProgress < 100) {
        return `Filament swap in progress (${Math.round(parsedProgress)}%)`;
    }
    return "Filament swap in progress";
}

function isFilamentRunoutEvent(data) {
    if (!data || typeof data !== "object") {
        return false;
    }
    if (
        data.commandType === MqttMsgType.ZZ_MQTT_CMD_FILAMENT_RUNOUT &&
        String(data.errorCode || "") === "0xFF01030001"
    ) {
        return true;
    }
    return (
        data.commandType === MqttMsgType.ZZ_MQTT_CMD_EVENT_NOTIFY &&
        Number(data.subType) === 2 &&
        Number(data.value) === 6
    );
}

export const _filamentStatus = {
    label: "Unknown",
    materialLabel: null,
    detail: null,
    issue: null,
    pauseReason: null,
    pendingRunout: false,
};
export const _timelapseRuntime = {
    capturing: false,
    activeCapture: false,
    paused: false,
    pauseReason: null,
    manualPaused: false,
    recovering: false,
    detail: null,
    promptStart: false,
    promptFilename: null,
    resumeAvailable: false,
    resumeFrameCount: 0,
};

export let videoEnabled = false;

export function applyRuntimeState(data) {
    if (!data || typeof data !== "object") {
        return;
    }

    const filament = data.filament || {};
    _filamentStatus.label = String(filament.label || "Unknown");
    _filamentStatus.materialLabel = filament.material_label || null;
    _filamentStatus.detail = filament.detail || null;
    _filamentStatus.issue = filament.issue || null;
    _filamentStatus.pauseReason = filament.pause_reason_label || null;
    _filamentStatus.pendingRunout = false;
    const timelapse = data.timelapse || {};
    _timelapseRuntime.capturing = !!timelapse.capturing;
    _timelapseRuntime.activeCapture = !!timelapse.active_capture;
    _timelapseRuntime.paused = !!timelapse.paused;
    _timelapseRuntime.pauseReason = timelapse.pause_reason || null;
    _timelapseRuntime.manualPaused = !!timelapse.manual_paused;
    _timelapseRuntime.recovering = !!timelapse.recovering;
    _timelapseRuntime.detail = timelapse.detail || null;
    _timelapseRuntime.promptStart = !!timelapse.prompt_start;
    _timelapseRuntime.promptFilename = timelapse.prompt_filename || null;
    _timelapseRuntime.resumeAvailable = !!timelapse.resume_available;
    _timelapseRuntime.resumeFrameCount = Number(timelapse.resume_frame_count || 0);
    if (Object.prototype.hasOwnProperty.call(data, "temperature")) {
        const temperature = data.temperature || {};
        updateFilamentServiceTemps({
            nozzleCurrent: temperature.nozzle,
            nozzleTarget: temperature.nozzle_target,
            bedCurrent: temperature.bed,
            bedTarget: temperature.bed_target,
        });
    }
    if (Object.prototype.hasOwnProperty.call(data, "telemetry")) {
        updateFanSpeed((data.telemetry || {}).fan_speed);
    }
    applyCameraRuntimeState(data.camera || {});

    if (data.print && data.print.state !== undefined) {
        _updatePrintControlButtons(_normalizePrintStateValue(data.print.state));
    }
    renderFilamentStatus();
    renderTimelapseRuntimeStatus();
    renderTimelapseActionCard();
    renderTimelapseControls();
}

export async function loadPrinterRuntimeState() {
    if (_printerRuntimeLoading || Date.now() < _printerRuntimeRetryAt) {
        return;
    }
    _printerRuntimeLoading = true;
    try {
        const { resp, data, error } = await apiFetch(withActivePrinterQuery("/api/printer/runtime-state"));
        const wait = retryAfterMs(resp.status, resp.headers.get("Retry-After"));
        _printerRuntimeRetryAt = wait ? Date.now() + wait : 0;
        if (error) {
            throw new Error(error);
        }
        applyRuntimeState(data);
    } finally {
        _printerRuntimeLoading = false;
    }
}

function startPrinterRuntimePolling() {
    loadPrinterRuntimeState().catch(function (err) {
        console.warn("Failed to load printer runtime state", err);
    });
    if (_printerRuntimePollInterval) {
        return;
    }
    _printerRuntimePollInterval = setInterval(whenVisible(function () {
        loadPrinterRuntimeState().catch(function (err) {
            console.warn("Failed to load printer runtime state", err);
        });
    }), PRINTER_RUNTIME_POLL_MS);
}

function processPrinterAlertEntries(entries, notifyUser) {
    if (!Array.isArray(entries) || !entries.length) {
        return;
    }
    const activePrinterIndex = getActivePrinterIndex();
    entries.forEach(function (entry) {
        if (!notifyUser || !entry || Number(entry.printer_index) === activePrinterIndex) {
            return;
        }
        const printerName = String(entry.printer_name || `Printer ${Number(entry.printer_index || 0) + 1}`);
        const title = String(entry.title || "Printer alert");
        const message = String(entry.message || title);
        flash_message(`${printerName}: ${message}`, entry.level || "warning", 0, {
            sticky: true,
            key: `printer-alert:${Number(entry.printer_index || 0)}:${String(entry.type || title)}`,
        });
    });
}

async function pollPrinterAlerts() {
    const params = new URLSearchParams({ limit: "20" });
    if (_printerAlertLastId > 0) {
        params.set("after", String(_printerAlertLastId));
    }
    const { data, error } = await apiFetch(`/api/printer/alerts?${params.toString()}`);
    if (error) {
        throw new Error(error);
    }

    const notifyUser = _printerAlertPollStarted;
    processPrinterAlertEntries(data.entries || [], notifyUser);
    _printerAlertLastId = data.last_id || _printerAlertLastId;
    _printerAlertPollStarted = true;
}

function startPrinterAlertPolling() {
    if (!document.getElementById("messages")) {
        return;
    }
    pollPrinterAlerts().catch(function (err) {
        console.warn("Failed to poll printer alerts", err);
    });
    window._intervalRegistry = window._intervalRegistry || {};
    if (window._intervalRegistry["printerAlertPoll"]) {
        clearInterval(window._intervalRegistry["printerAlertPoll"]);
    }
    window._intervalRegistry["printerAlertPoll"] = setInterval(whenVisible(function () {
        pollPrinterAlerts().catch(function (err) {
            console.warn("Failed to poll printer alerts", err);
        });
    }), PRINTER_ALERT_POLL_MS);
}

/**
 * Highlight active video profile button.
 * @param {string} profileId
 */
function setVideoProfileActive(profileId) {
    if (!profileId) {
        return;
    }
    const profileKey = String(profileId).toLowerCase();
    const buttons = $(".video-profile-btn");
    if (!buttons.length) {
        return;
    }
    buttons.each(function () {
        const btn = $(this);
        const isActive = btn.data("video-profile") === profileKey;
        btn.toggleClass("active", isActive);
        btn.attr("aria-pressed", isActive ? "true" : "false");
    });
}

/**
 * AutoWebSocket class
 *
 * This class wraps a WebSocket, and makes it automatically reconnect if the
 * connection is lost.
 */
export function setConnectionBadge(selector, tone) {
    $(selector)
        .removeClass("text-bg-success text-bg-danger text-bg-secondary text-bg-warning")
        .addClass(`text-bg-${tone}`);
}

let uploadBar;
let uploadLabel;
let uploadMeta;

let uploadName = "";
let uploadSize = 0;

function setUploadProgress(percent) {
    if (!uploadBar.length) {
        return;
    }
    const pct = Math.max(0, Math.min(100, percent));
    uploadBar.attr("aria-valuenow", pct);
    uploadBar.attr("style", `width: ${pct}%`);
    uploadLabel.text(`${pct}%`);
}

function resetUploadProgress(message) {
    if (!uploadBar.length) {
        return;
    }
    uploadBar.removeClass("bg-danger");
    setUploadProgress(0);
    uploadMeta.text(message || "Idle");
    uploadName = "";
    uploadSize = 0;
}

const Z_OFFSET_STEP_MM = 0.01;
const Z_OFFSET_MIN_MM = -2.0;
const Z_OFFSET_MAX_MM = 2.0;
let _zOffsetCurrentMm = null;

export function setZOffsetControlsEnabled(enabled) {
    $("#z-offset-set-btn").prop("disabled", !enabled);
    $("#z-offset-minus-btn").prop("disabled", !enabled);
    $("#z-offset-plus-btn").prop("disabled", !enabled);
    $("#z-offset-target").prop("disabled", !enabled);
}

export function normalizeZOffsetMm(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) {
        return null;
    }
    const clamped = Math.min(Z_OFFSET_MAX_MM, Math.max(Z_OFFSET_MIN_MM, number));
    return Math.round(clamped * 100) / 100;
}

function extractZOffsetMm(payload) {
    if (!payload || typeof payload !== "object") {
        return null;
    }
    const keys = ["value", "zAxisRecoup", "z_axis_recoup", "zOffset", "z_offset"];
    for (const key of keys) {
        if (!(key in payload)) {
            continue;
        }
        const steps = Number(payload[key]);
        if (Number.isFinite(steps)) {
            return normalizeZOffsetMm(steps * Z_OFFSET_STEP_MM);
        }
    }
    if ("mm" in payload) {
        return normalizeZOffsetMm(payload.mm);
    }
    return null;
}

function formatZOffsetMm(value) {
    const mm = normalizeZOffsetMm(value);
    return mm === null ? "unknown" : `${mm.toFixed(2)} mm`;
}

export function setZOffsetStatus(message, category = "secondary") {
    const el = document.getElementById("z-offset-status");
    if (!el) {
        return;
    }
    if (!message) {
        el.innerHTML = "";
        return;
    }
    el.innerHTML = `<div class="alert alert-${category} py-2 small mb-0">${escapeHtml(message)}</div>`;
}

export function applyZOffsetState(zOffset, options = {}) {
    const currentEl = document.getElementById("z-offset-current");
    const targetEl = document.getElementById("z-offset-target");
    if (!currentEl || !targetEl || !zOffset) {
        return;
    }

    const mm = extractZOffsetMm(zOffset);
    if (mm === null) {
        currentEl.textContent = "unknown";
        setZOffsetControlsEnabled(false);
        return;
    }

    _zOffsetCurrentMm = mm;
    currentEl.textContent = formatZOffsetMm(mm);
    setZOffsetControlsEnabled(true);

    if (options.populateTarget || !String(targetEl.value || "").trim()) {
        targetEl.value = mm.toFixed(2);
    }

    if (options.statusMessage) {
        setZOffsetStatus(options.statusMessage, options.statusCategory || "secondary");
    }
}

export async function zOffsetRequest(url, payload = null) {
    const { data, error } = await apiFetch(
        withActivePrinterQuery(url),
        payload ? { method: "POST", json: payload } : { method: "GET" },
    );
    if (error) {
        throw new Error(error);
    }
    return data;
}

export async function loadZOffset(refresh = false, options = {}) {
    const data = refresh
        ? await zOffsetRequest("/api/printer/z-offset/refresh", {})
        : await zOffsetRequest("/api/printer/z-offset");

    applyZOffsetState(data.z_offset, {
        populateTarget: options.populateTarget === true,
        statusMessage: options.statusMessage ? data.message || options.statusMessage : null,
        statusCategory: options.statusCategory || "secondary",
    });
    return data;
}

/**
 * Auto web sockets
 */
const sockets = {};

// MQTT staleness tracking for Reconnect button
var _mqttLastMessageAt = 0;
var _mqttReconnectVisible = false;

function _updateMqttReconnectButton() {
    if (!$("#mqtt-reconnect-hint").length) return;
    var stale = _mqttLastMessageAt > 0 && Date.now() - _mqttLastMessageAt > 90000;
    if (stale !== _mqttReconnectVisible) {
        _mqttReconnectVisible = stale;
        $("#mqtt-reconnect-hint").toggle(stale);
    }
}

function triggerMqttReconnect(e) {
    if (e) e.preventDefault();
    _printerRuntimeRetryAt = 0; // the back-off ends now; poll again at once
    apiFetch(withActivePrinterQuery("/api/mqtt/reconnect"), { method: "POST", parse: "none" }).catch(function (err) {
        console.warn("mqtt reconnect failed", err);
    });
    // Optimistically hide and reset timer so we don't double-trigger
    _mqttLastMessageAt = Date.now();
    _updateMqttReconnectButton();
}

let videoPlayer;

const updateVideoResolution = () => {
    if (!videoPlayer) {
        return;
    }
    const width = videoPlayer.videoWidth;
    const height = videoPlayer.videoHeight;
    if (width && height) {
        $("#video-resolution").text(`Current: ${width}x${height}`);
    }
};

const ctrlPendingMessages = [];
function sendCtrlMessage(payload) {
    const message = JSON.stringify(payload);
    if (sockets.ctrl.ws && sockets.ctrl.ws.readyState === WebSocket.OPEN) {
        try {
            sockets.ctrl.ws.send(message);
            return true;
        } catch (err) {
            console.warn("ctrl socket: send failed, queueing message", err);
        }
    }
    ctrlPendingMessages.push(message);
    return false;
}

function flushCtrlMessages() {
    if (!sockets.ctrl.ws || sockets.ctrl.ws.readyState !== WebSocket.OPEN) {
        return;
    }
    while (ctrlPendingMessages.length) {
        const message = ctrlPendingMessages.shift();
        try {
            sockets.ctrl.ws.send(message);
        } catch (err) {
            ctrlPendingMessages.unshift(message);
            console.warn("ctrl socket: failed to flush queued message", err);
            return;
        }
    }
}

export function setPrinterVideoEnabled(enabled) {
    videoEnabled = !!enabled;
    if (videoEnabled) {
        $("#vplayer").show();
        $("#video-toggle").html('<i class="bi bi-camera-video-off"></i> Disable Video');
        sendCtrlMessage({ video_enabled: true });
        sockets.video.autoReconnect = true;
        if (!sockets.video.ws) {
            sockets.video.connect();
        }
    } else {
        $("#vplayer").hide();
        $("#video-toggle").html('<i class="bi bi-camera-video"></i> Enable Video');
        sendCtrlMessage({ video_enabled: false });
        sockets.video.autoReconnect = false;
        if (sockets.video.ws) {
            try {
                sockets.video.ws.close();
            } catch (_) {}
            sockets.video.ws = null;
        }
        $("#video-resolution").text("Current: -");
    }
    renderCameraUi();
}

/**
 * Highlight the active light button.
 * @param {boolean|null} on - true = light on, false = light off, null = unknown
 */
function setLightActive(on) {
    $("#light-on")
        .toggleClass("active", on === true)
        .attr("aria-pressed", on === true ? "true" : "false");
    $("#light-off")
        .toggleClass("active", on === false)
        .attr("aria-pressed", on === false ? "true" : "false");
}

/**
 * Printer Control Logic
 */
export function sendPrinterGCode(gcode) {
    if (!gcode) return;
    apiFetch(withActivePrinterQuery("/api/printer/gcode"), {
        method: "POST",
        json: { gcode: gcode },
        parse: "none",
    }).catch((err) => console.error("Failed to send GCode:", err));
}

function sendPrinterHome(axis) {
    const targetAxis = axis || "all";
    apiFetch(withActivePrinterQuery("/api/printer/home"), {
        method: "POST",
        json: { axis: targetAxis },
        parse: "none",
    }).catch((err) => console.error("Failed to send home command:", err));
}

function sendPrintControl(value) {
    apiFetch(withActivePrinterQuery("/api/printer/control"), {
        method: "POST",
        json: { value: value },
        parse: "none",
    }).catch((err) => console.error("Failed to send print control:", err));
}

const PRINT_CONTROL = {
    PAUSE: 2,
    RESUME: 3,
    STOP: 4,
};

// ct=1000 state values
export const PRINT_STATE = { IDLE: 0, PRINTING: 1, PAUSED: 2, CALIBRATING: 8, STOPPING: 9, PENDING_START: 10 };

export let _currentPrintState;

let _lastStopCommandAt = 0;

export function _normalizePrintStateValue(value) {
    // Some firmware reports resume as ct=1000 value=3, while others report printing (1).
    if (value === 3) {
        return PRINT_STATE.PRINTING;
    }
    return value;
}

function _isPrintStateActive(state = _currentPrintState) {
    const normalizedState = _normalizePrintStateValue(state);
    return (
        normalizedState === PRINT_STATE.PRINTING ||
        normalizedState === PRINT_STATE.PAUSED ||
        normalizedState === PRINT_STATE.CALIBRATING ||
        normalizedState === PRINT_STATE.STOPPING ||
        normalizedState === PRINT_STATE.PENDING_START
    );
}

function _isStoredFileSourcePath(filePath) {
    const path = String(filePath || "");
    return path.startsWith("/tmp/udisk/") || path.startsWith("/usr/data/local/model/");
}

export function _updatePrintControlButtons(state) {
    const normalizedState = _normalizePrintStateValue(state);
    _currentPrintState = normalizedState;
    const printing = normalizedState === PRINT_STATE.PRINTING;
    const paused = normalizedState === PRINT_STATE.PAUSED;
    const stopping = normalizedState === PRINT_STATE.STOPPING;
    const preparing = normalizedState === PRINT_STATE.CALIBRATING;
    const pendingStart = normalizedState === PRINT_STATE.PENDING_START;
    const active = printing || paused || preparing || stopping || pendingStart;
    $("#print-pause").toggleClass("d-none", !printing || stopping);
    $("#print-resume").toggleClass("d-none", !paused || stopping);
    $("#print-stop").toggleClass("d-none", !active);
    $("#print-pause").prop("disabled", stopping);
    $("#print-resume").prop("disabled", stopping);
    $("#print-stop").prop("disabled", stopping);
    updateGCodeStorageControls();
    if (!isGCodeStorageLocked()) {
        maybeRefreshGCodeStorageAfterUnlock();
    }
    renderFilamentStatus();
}

const getStepDist = () => $('input[name="step-dist"]:checked').val() || "1";
let _lastHomeCommandAt = 0;
let _lastHomeCommand = null;

function sendHomeCommand(axis) {
    const now = Date.now();
    if (_lastHomeCommand === axis && now - _lastHomeCommandAt < 1000) {
        return;
    }
    _lastHomeCommandAt = now;
    _lastHomeCommand = axis;
    sendPrinterHome(axis);
}

let homeTabBtn;

let homeTabPane;

export function init() {
    document.addEventListener("visibilitychange", function () {
        if (document.hidden) return;
        // Shown again: refresh what the hidden tab skipped, instead of waiting a poll period.
        if (_printerRuntimePollInterval) {
            loadPrinterRuntimeState().catch(function (err) {
                console.warn("Failed to load printer runtime state", err);
            });
        }
        if (_homeConsoleInterval) {
            pollHomeConsoleUpdates();
        }
    });

    uploadBar = $("#upload-progressbar");
    uploadLabel = $("#upload-progress");
    uploadMeta = $("#upload-progress-meta");

    window._intervalRegistry = window._intervalRegistry || {};
    if (window._intervalRegistry["mqttReconnectButton"]) {
        clearInterval(window._intervalRegistry["mqttReconnectButton"]);
    }
    window._intervalRegistry["mqttReconnectButton"] = setInterval(_updateMqttReconnectButton, 5000);
    $(document).on("click", "#btn-mqtt-reconnect", triggerMqttReconnect);

    sockets.mqtt = new AutoWebSocket({
        name: "mqtt socket",
        url: `${location.protocol.replace("http", "ws")}//${location.host}/ws/mqtt?printer_index=${encodeURIComponent(getActivePrinterIndex())}`,
        badge: "#badge-mqtt",

        opened: function () {
            _mqttLastMessageAt = Date.now();
            _updateMqttReconnectButton();
        },

        message: function (ev) {
            _mqttLastMessageAt = Date.now();
            _printerRuntimeRetryAt = 0; // the printer is talking: no reconnect back-off to wait out
            let data = null;
            try {
                data = JSON.parse(ev.data);
            } catch (err) {
                console.warn("mqtt socket: failed to parse message", err);
                return;
            }
            if (data.commandType == MqttMsgType.ZZ_MQTT_CMD_EVENT_NOTIFY) {
                if (Number(data.subType) === 2 && Number(data.value) === 6) {
                    _filamentStatus.pendingRunout = false;
                    _filamentStatus.label = "Not Loaded";
                    _filamentStatus.detail =
                        _currentPrintState === PRINT_STATE.PAUSED
                            ? "Paused: Filament runout. Reload filament to continue."
                            : "Filament runout or break detected.";
                    _filamentStatus.issue = "runout";
                    _filamentStatus.pauseReason = "Filament runout";
                    renderFilamentStatus();
                    return;
                }
                // Printer state machine: normalize firmware resume acknowledgements for UI controls.
                const normalizedState = _normalizePrintStateValue(data.value);
                const wasPausedForFilament =
                    _currentPrintState === PRINT_STATE.PAUSED &&
                    !!_filamentStatus.pauseReason &&
                    _filamentStatus.issue === "runout";
                if (
                    normalizedState === PRINT_STATE.PAUSED &&
                    _filamentStatus.pendingRunout &&
                    _filamentStatus.issue !== "runout"
                ) {
                    _filamentStatus.pendingRunout = false;
                    _filamentStatus.label = "Not Loaded";
                    _filamentStatus.detail = "Paused: Filament runout. Reload filament to continue.";
                    _filamentStatus.issue = "runout";
                    _filamentStatus.pauseReason = "Filament runout";
                }
                if (normalizedState === PRINT_STATE.PRINTING && wasPausedForFilament) {
                    _filamentStatus.label = "Loaded";
                    _filamentStatus.detail = null;
                    _filamentStatus.issue = null;
                }
                if (normalizedState !== PRINT_STATE.PAUSED) {
                    _filamentStatus.pauseReason = null;
                    if (_filamentStatus.issue !== "runout") {
                        _filamentStatus.pendingRunout = false;
                    }
                }
                _updatePrintControlButtons(normalizedState);
                if (typeof _onMqttStateChange === "function") {
                    _onMqttStateChange(data.value);
                }
            } else if (data.commandType == MqttMsgType.ZZ_MQTT_CMD_PRINT_SCHEDULE) {
                // ZZ_MQTT_CMD_PRINT_SCHEDULE: time=remaining, totalTime=elapsed, progress=0-10000
                if (data.name && _isPrintStateActive()) {
                    $("#print-name").text(data.name);
                }
                const remainingText = getTime(data.time);
                if (remainingText !== null) {
                    $("#time-remain").text(remainingText);
                }
                if (data.totalTime !== undefined) {
                    const elapsedText = getTime(data.totalTime);
                    if (elapsedText !== null) {
                        $("#time-elapsed").text(elapsedText);
                    }
                }
                if (data.progress !== undefined) {
                    const progress = Math.min(100, Math.round(data.progress / 100));
                    $("#progressbar").attr("aria-valuenow", progress);
                    $("#progressbar").attr("style", `width: ${progress}%`);
                    $("#progress").text(`${progress}%`);
                    document.title =
                        progress > 0 && progress < 100 ? `\u{1F5A8}\uFE0F ${progress}% | ankerctl` : "ankerctl";
                }
            } else if (data.commandType == MqttMsgType.ZZ_MQTT_CMD_NOZZLE_TEMP) {
                // Returns Nozzle Temp
                const current = getTempRounded(data.currentTemp);
                $("#nozzle-temp").text(`${current}°C`);
                if (data.hasOwnProperty("targetTemp")) {
                    const target = getTempRounded(data.targetTemp);
                    if (!$("#set-nozzle-temp").is(":focus")) {
                        $("#set-nozzle-temp").val(target);
                    }
                    updateFilamentServiceTemps({
                        nozzleCurrent: current,
                        nozzleTarget: target,
                    });
                } else {
                    updateFilamentServiceTemps({
                        nozzleCurrent: current,
                    });
                }
                pushTempData("nozzle", getTemp(data.currentTemp), getTemp(data.targetTemp));
            } else if (data.commandType == MqttMsgType.ZZ_MQTT_CMD_HOTBED_TEMP) {
                // Returns Bed Temp
                const current = getTempRounded(data.currentTemp);
                $("#bed-temp").text(`${current}°C`);
                if (data.hasOwnProperty("targetTemp")) {
                    const target = getTempRounded(data.targetTemp);
                    if (!$("#set-bed-temp").is(":focus")) {
                        $("#set-bed-temp").val(target);
                    }
                    updateFilamentServiceTemps({
                        bedCurrent: current,
                        bedTarget: target,
                    });
                } else {
                    updateFilamentServiceTemps({
                        bedCurrent: current,
                    });
                }
                pushTempData("bed", getTemp(data.currentTemp), getTemp(data.targetTemp));
            } else if (data.commandType == MqttMsgType.ZZ_MQTT_CMD_FAN_SPEED) {
                // Returns part cooling fan speed as a percentage.
                updateFanSpeed(data.value);
            } else if (data.commandType == MqttMsgType.ZZ_MQTT_CMD_PRINT_SPEED) {
                // Returns Print Speed
                const X = getSpeedFactor(data.value);
                $("#print-speed").text(`${data.value} mm/s ${X}`);
            } else if (data.commandType == MqttMsgType.ZZ_MQTT_CMD_AUTO_LEVELING) {
                // auto_leveling: value = current probe point (1 center + 7×7 = 50 points total)
                const point = data.value;
                const total = 50;
                const pct = Math.min(100, Math.round((point / total) * 100));
                const statusEl = document.getElementById("bed-level-status");
                if (statusEl) {
                    statusEl.innerHTML =
                        `<div class="alert alert-info py-1 small mb-0">` +
                        `<div class="d-flex justify-content-between mb-1">` +
                        `<span>Auto-Leveling… Point ${escapeHtml(point)} / ${total}</span>` +
                        `<span>${pct}%</span></div>` +
                        `<div class="progress" style="height:6px;">` +
                        `<div class="progress-bar progress-bar-striped progress-bar-animated" ` +
                        `style="width:${pct}%" aria-valuenow="${pct}"></div></div></div>`;
                }
            } else if (data.commandType == MqttMsgType.ZZ_MQTT_CMD_Z_AXIS_RECOUP) {
                applyZOffsetState(data, { populateTarget: false });
            } else if (
                data.commandType == MqttMsgType.ZZ_MQTT_CMD_FILAMENT_RUNOUT &&
                String(data.errorCode || "") === "0xFF01030001"
            ) {
                _filamentStatus.pendingRunout = true;
            } else if (
                data.commandType == MqttMsgType.ZZ_MQTT_CMD_FILAMENT_RUNOUT_CLEAR &&
                String(data.errorCode || "") === "0xFF01030001"
            ) {
                if (_filamentStatus.issue !== "runout") {
                    _filamentStatus.pendingRunout = false;
                }
            } else if (isFilamentRunoutEvent(data)) {
                _filamentStatus.pendingRunout = false;
                _filamentStatus.label = "Not Loaded";
                _filamentStatus.detail =
                    _currentPrintState === PRINT_STATE.PAUSED
                        ? "Paused: Filament runout. Reload filament to continue."
                        : "Filament runout or break detected.";
                _filamentStatus.issue = "runout";
                _filamentStatus.pauseReason = "Filament runout";
                renderFilamentStatus();
            } else if (data.commandType == MqttMsgType.ZZ_MQTT_CMD_ENTER_OR_QUIT_MATERIEL) {
                const label = getFilamentStateLabel(data.value, data.progress, data.stepLen);
                const inFilamentRunoutPause =
                    _currentPrintState === PRINT_STATE.PAUSED &&
                    !!_filamentStatus.pauseReason &&
                    _filamentStatus.issue === "runout";
                if (inFilamentRunoutPause && label === "Loaded") {
                    _filamentStatus.label = "Not Loaded";
                    _filamentStatus.detail = null;
                } else {
                    _filamentStatus.label = label;
                    _filamentStatus.detail = getFilamentStateDetail(label, data.progress);
                }
                if (!inFilamentRunoutPause && (label === "Changing" || label === "Loaded")) {
                    _filamentStatus.issue = null;
                    _filamentStatus.pendingRunout = false;
                }
                renderFilamentStatus();
            } else if (data.commandType == MqttMsgType.ZZ_MQTT_CMD_PREVIEW_IMAGE_URL) {
                // Print start notification or storage preview; only active prints should rename Home.
                const filePath = data.filePath || "";
                const baseName = filePath.split("/").pop().split("\\").pop();
                if (baseName && _isPrintStateActive() && !_isStoredFileSourcePath(filePath)) {
                    $("#print-name").text(baseName);
                }
            } else if (data.commandType == MqttMsgType.ZZ_MQTT_CMD_MODEL_LAYER) {
                // Returns Layer Info — layer display only; progress comes from ct=1001
                const layer = `${data.real_print_layer} / ${data.total_layer}`;
                $("#print-layer").text(layer);
            } else {
                console.log("Unhandled mqtt message:", data);
            }
        },

        close: function () {
            $("#print-name").text("");
            $("#time-elapsed").text("00:00:00");
            $("#time-remain").text("00:00:00");
            $("#progressbar").attr("aria-valuenow", 0);
            $("#progressbar").attr("style", "width: 0%");
            $("#progress").text("0%");
            $("#nozzle-temp").text("0°C");
            $("#set-nozzle-temp").val(0);
            $("#bed-temp").text("0°C");
            $("#set-bed-temp").val(0);
            updateFilamentServiceTemps({
                nozzleCurrent: null,
                nozzleTarget: null,
                bedCurrent: null,
                bedTarget: null,
            });
            $("#print-speed").text("0 mm/s");
            updateFanSpeed(null);
            $("#print-layer").text("0 / 0");
            _filamentStatus.label = "Unknown";
            _filamentStatus.materialLabel = null;
            _filamentStatus.detail = null;
            _filamentStatus.issue = null;
            _filamentStatus.pauseReason = null;
            _filamentStatus.pendingRunout = false;
            renderFilamentStatus();
            document.title = "ankerctl";
            _updatePrintControlButtons(PRINT_STATE.IDLE);
            _zOffsetCurrentMm = null;
            $("#z-offset-current").text("unknown");
            setZOffsetControlsEnabled(false);
        },
    });

    /**
     * Initializing a new instance of JMuxer for video playback
     */
    sockets.video = new AutoWebSocket({
        name: "Video socket",
        url: `${location.protocol.replace("http", "ws")}//${location.host}/ws/video?printer_index=${encodeURIComponent(getActivePrinterIndex())}`,
        badge: "#badge-video",
        binary: true,
        reconnect: 2000,

        open: function () {
            this.videoQueue = [];
            this.videoBufferMinPackets = 2;
            this.videoBufferDelayMs = 120;
            this.videoBufferMaxPackets = 120;
            this.videoBufferCatchupPackets = 24;
            this.videoPumpMaxPacketsPerTick = 24;
            this.videoBuffering = true;
            this.jmuxer = new JMuxer({
                node: "player",
                mode: "video",
                flushingTime: 0,
                fps: 15,
                // debug: true,
                onError: function (data) {
                    console.warn("JMuxer video error", data);
                },
            });
            this.videoPump = window.setInterval(() => {
                if (!this.jmuxer) return;

                const now = window.performance && window.performance.now ? window.performance.now() : Date.now();
                if (this.videoBuffering) {
                    const firstPacket = this.videoQueue[0];
                    const firstPacketAge = firstPacket ? now - firstPacket.receivedAt : 0;
                    if (
                        this.videoQueue.length < this.videoBufferMinPackets &&
                        firstPacketAge < this.videoBufferDelayMs
                    ) {
                        return;
                    }
                    this.videoBuffering = false;
                }

                let fedPackets = 0;
                while (this.videoQueue.length && fedPackets < this.videoPumpMaxPacketsPerTick) {
                    const packet = this.videoQueue[0];
                    const packetAge = now - packet.receivedAt;
                    if (packetAge < this.videoBufferDelayMs && this.videoQueue.length <= this.videoBufferMinPackets) {
                        break;
                    }
                    this.videoQueue.shift();
                    try {
                        this.jmuxer.feed({
                            video: new Uint8Array(packet.data),
                        });
                    } catch (err) {
                        console.log({ type: "video", name: err?.name || "feed", error: err?.message || String(err) });
                        this.videoBuffering = true;
                        return;
                    }
                    fedPackets++;
                }

                if (!fedPackets && !this.videoQueue.length) {
                    this.videoBuffering = true;
                }
            }, 16);
        },

        message: function (event) {
            if (!(event.data instanceof ArrayBuffer) || event.data.byteLength === 0) {
                return;
            }
            if (!this.videoQueue) {
                this.videoQueue = [];
            }
            const now = window.performance && window.performance.now ? window.performance.now() : Date.now();
            this.videoQueue.push({
                // event.data is a fresh ArrayBuffer per message, no copy needed
                data: event.data,
                receivedAt: now,
            });
            if (this.videoQueue.length > this.videoBufferMaxPackets) {
                const keepPackets = Math.max(this.videoBufferCatchupPackets, this.videoBufferMinPackets);
                this.videoQueue.splice(0, this.videoQueue.length - keepPackets);
                this.videoBuffering = true;
            }
        },

        close: function () {
            if (this.videoPump) {
                window.clearInterval(this.videoPump);
                this.videoPump = null;
            }
            this.videoQueue = [];
            this.videoBuffering = true;

            if (!this.jmuxer) return;

            this.jmuxer.destroy();
            this.jmuxer = null;

            /* Clear video source (to show loading animation) */
            $("#player").attr("src", "");
            $("#video-resolution").text("Current: -");

            $(this.badge).removeClass("text-bg-warning text-bg-success").addClass("text-bg-danger");
        },
    });

    videoPlayer = document.getElementById("player");

    if (videoPlayer) {
        videoPlayer.addEventListener("loadedmetadata", updateVideoResolution);
        videoPlayer.addEventListener("loadeddata", updateVideoResolution);
        videoPlayer.addEventListener("resize", updateVideoResolution);
    }

    sockets.ctrl = new AutoWebSocket({
        name: "Control socket",
        url: `${location.protocol.replace("http", "ws")}//${location.host}/ws/ctrl?printer_index=${encodeURIComponent(getActivePrinterIndex())}`,
        badge: "#badge-ctrl",
        opened: flushCtrlMessages,
        message: function (event) {
            let data = null;
            try {
                data = JSON.parse(event.data);
            } catch (err) {
                return;
            }
            flushCtrlMessages();
            if (data.ankerctl) {
                setConnectionBadge("#badge-ctrl", "warning");
            }
            if (data.video_profile) {
                setVideoProfileActive(data.video_profile);
            }
        },
    });

    sockets.pppp_state = new AutoWebSocket({
        name: "PPPP socket",
        url: `${location.protocol.replace("http", "ws")}//${location.host}/ws/pppp-state?printer_index=${encodeURIComponent(getActivePrinterIndex())}`,
        badge: "#badge-pppp",
        reconnect: 5000,

        message: function (event) {
            let data = null;
            try {
                data = JSON.parse(event.data);
            } catch (err) {
                console.warn("pppp socket: failed to parse message", err);
                return;
            }
            if (data.status === "connected") {
                setConnectionBadge(this.badge, "success");
                if (data.source === "service") {
                    setConnectionBadge("#badge-ctrl", "success");
                } else {
                    setConnectionBadge("#badge-ctrl", "warning");
                }
            } else if (data.status === "disconnected") {
                setConnectionBadge(this.badge, "warning");
                setConnectionBadge("#badge-ctrl", "warning");
            } else if (data.status === "connecting") {
                setConnectionBadge(this.badge, "warning");
                setConnectionBadge("#badge-ctrl", "warning");
            } else if (data.status === "dormant") {
                setConnectionBadge(this.badge, "secondary");
                setConnectionBadge("#badge-ctrl", "warning");
            }
        },
    });

    sockets.upload = new AutoWebSocket({
        name: "Upload socket",
        url: `${location.protocol.replace("http", "ws")}//${location.host}/ws/upload`,
        reconnect: 2000,
        message: function (event) {
            let data = null;
            try {
                data = JSON.parse(event.data);
            } catch (err) {
                return;
            }
            if (!data) {
                return;
            }
            if (data.name) {
                uploadName = data.name;
            }
            if (typeof data.size === "number") {
                uploadSize = data.size;
            }
            if (data.status === "start") {
                uploadBar.removeClass("bg-danger");
                setUploadProgress(0);
                const sizeText = uploadSize ? ` (${formatBytes(uploadSize)})` : "";
                uploadMeta.text(uploadName ? `Starting upload: ${uploadName}${sizeText}` : "Starting upload");
            } else if (data.status === "progress") {
                const total = data.size || uploadSize;
                const sent = data.sent || 0;
                const percent = total ? Math.round((sent / total) * 100) : 0;
                setUploadProgress(percent);
                const metaName = uploadName ? `Uploading ${uploadName}` : "Uploading";
                const metaSize = total ? ` (${formatBytes(sent)} / ${formatBytes(total)})` : "";
                uploadMeta.text(`${metaName}${metaSize}`);
            } else if (data.status === "done") {
                uploadBar.removeClass("bg-danger");
                setUploadProgress(100);
                const total = data.size || uploadSize;
                const sizeText = total ? ` (${formatBytes(total)})` : "";
                if (data.start_print === true) {
                    uploadMeta.text(
                        uploadName
                            ? `Upload complete, printer preparing: ${uploadName}${sizeText}`
                            : "Upload complete, printer preparing",
                    );
                    if (_currentPrintState === PRINT_STATE.IDLE) {
                        if (uploadName) {
                            $("#print-name").text(uploadName);
                        }
                        _updatePrintControlButtons(PRINT_STATE.PENDING_START);
                    }
                } else {
                    uploadMeta.text(uploadName ? `Upload complete: ${uploadName}${sizeText}` : "Upload complete");
                }
            } else if (data.status === "error") {
                uploadBar.addClass("bg-danger");
                setUploadProgress(0);
                const errorText = data.error ? `: ${data.error}` : "";
                uploadMeta.text(`Upload failed${errorText}`);
            }
        },
        close: function () {
            resetUploadProgress("Idle");
        },
    });

    if ($("#badge-mqtt").length) {
        sockets.mqtt.connect();
    }
    if ($("#badge-ctrl").length) {
        sockets.ctrl.connect();
    }
    if ($("#badge-pppp").length) {
        sockets.pppp_state.connect();
    }
    if ($("#upload-progressbar").length) {
        sockets.upload.connect();
    }
    startPrinterRuntimePolling();

    sockets.video.autoReconnect = false;

    $("#video-toggle").on("click", function () {
        setPrinterVideoEnabled(!videoEnabled);
    });

    $(document).on("click", ".external-preview-toggle, #external-preview-toggle", function () {
        setExternalCameraPreviewEnabled(!_externalCameraPreviewEnabled);
    });

    /**
     * On click of element with id "light-on", sends JSON data to wsctrl to turn light on
     */
    $("#light-on").on("click", function () {
        sendCtrlMessage({ light: true });
        setLightActive(true);
        return false;
    });

    /**
     * On click of element with id "light-off", sends JSON data to wsctrl to turn light off
     */
    $("#light-off").on("click", function () {
        sendCtrlMessage({ light: false });
        setLightActive(false);
        return false;
    });

    /**
     * On click of video profile buttons, sends JSON data to wsctrl to set video profile
     */
    $(".video-profile-btn").on("click", function () {
        const profile = $(this).data("video-profile");
        setVideoProfileActive(profile);
        sendCtrlMessage({ video_profile: profile });
        return false;
    });

    _currentPrintState = PRINT_STATE.IDLE;

    $("#move-x-plus").on("click", function () {
        sendPrinterGCode(`G91\nG0 X${getStepDist()} F3000\nG90`);
        return false;
    });
    $("#move-x-minus").on("click", function () {
        sendPrinterGCode(`G91\nG0 X-${getStepDist()} F3000\nG90`);
        return false;
    });
    $("#move-y-plus").on("click", function () {
        sendPrinterGCode(`G91\nG0 Y${getStepDist()} F3000\nG90`);
        return false;
    });
    $("#move-y-minus").on("click", function () {
        sendPrinterGCode(`G91\nG0 Y-${getStepDist()} F3000\nG90`);
        return false;
    });
    $("#move-z-plus").on("click", function () {
        sendPrinterGCode(`G91\nG0 Z${getStepDist()} F600\nG90`);
        return false;
    });
    $("#move-z-minus").on("click", function () {
        sendPrinterGCode(`G91\nG0 Z-${getStepDist()} F600\nG90`);
        return false;
    });

    $("#control-home-xy").on("click", function () {
        sendHomeCommand("xy");
        return false;
    });
    $("#control-home-z").on("click", function () {
        sendHomeCommand("z");
        return false;
    });
    $("#control-home-all").on("click", function () {
        sendHomeCommand("all");
        return false;
    });

    /**
     * Temperature Control Logic
     */
    $("#set-nozzle-temp").on("change", function () {
        const raw = parseInt($(this).val(), 10);
        if (isNaN(raw)) return;
        const max = parseInt($(this).attr("max"), 10) || 260;
        const temp = Math.max(0, Math.min(max, raw));
        $(this).val(temp);
        sendPrinterGCode(`M104 S${temp}`);
    });

    $("#set-bed-temp").on("change", function () {
        const raw = parseInt($(this).val(), 10);
        if (isNaN(raw)) return;
        const max = parseInt($(this).attr("max"), 10) || 100;
        const temp = Math.max(0, Math.min(max, raw));
        $(this).val(temp);
        sendPrinterGCode(`M140 S${temp}`);
    });

    $(".preheat-preset").on("click", function () {
        const nozzle = $(this).attr("data-nozzle");
        const bed = $(this).attr("data-bed");
        sendPrinterGCode(`M104 S${nozzle}\nM140 S${bed}`);
        return false;
    });

    /**
     * Snapshot Button
     */
    $(document).on("click", "#snapshot-btn, #snapshot-btn-secondary", async function () {
        const btn = $(this);
        btn.prop("disabled", true);
        try {
            const { data: blob, error } = await apiFetch(
                `/api/snapshot?printer_index=${encodeURIComponent(getActivePrinterIndex())}&save=1`,
                { parse: "blob" },
            );
            if (error) {
                const msg = error;
                const banner = /^snapshot\b/i.test(msg) ? msg : `Snapshot failed: ${msg}`;
                flash_message(banner, "warning");
                return;
            }

            const url = URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = url;
            a.download = `ankerctl_snapshot_${Date.now()}.jpg`;
            a.click();
            URL.revokeObjectURL(url);
            flash_message("Snapshot downloaded and saved to Snapshots.", "success", 4000);
            loadTimelapseSnapshots();
        } catch (err) {
            const msg = err.message || String(err);
            const banner = /^snapshot\b/i.test(msg) ? msg : `Snapshot failed: ${msg}`;
            flash_message(banner, "warning");
        } finally {
            btn.prop("disabled", false);
        }
    });

    homeTabBtn = document.querySelector('button[data-bs-target="#home"]');
    if (homeTabBtn) {
        homeTabBtn.addEventListener("shown.bs.tab", function () {
            startHomeConsoleViewer();
        });
        homeTabBtn.addEventListener("hidden.bs.tab", function () {
            stopHomeConsoleViewer();
        });
    }

    homeTabPane = document.getElementById("home");
    if (homeTabPane && homeTabPane.classList.contains("show")) {
        startHomeConsoleViewer();
    }

    startPrinterAlertPolling();

    $("#print-pause").on("click", function () {
        sendPrintControl(PRINT_CONTROL.PAUSE);
        _updatePrintControlButtons(PRINT_STATE.PAUSED);
        return false;
    });
    $("#print-resume").on("click", function () {
        sendPrintControl(PRINT_CONTROL.RESUME);
        _updatePrintControlButtons(PRINT_STATE.PRINTING);
        return false;
    });
    $("#print-stop").on("click", function () {
        const now = Date.now();
        if (now - _lastStopCommandAt < 1000) {
            return false;
        }
        const preparing = _currentPrintState === PRINT_STATE.CALIBRATING;
        const pendingStart = _currentPrintState === PRINT_STATE.PENDING_START;
        const confirmText = preparing
            ? "Cancel the printer prepare phase before the print starts?"
            : pendingStart
              ? "Cancel the pending print before it starts?"
              : "Are you sure you want to stop the print?";
        if (confirm(confirmText)) {
            _lastStopCommandAt = now;
            sendPrintControl(PRINT_CONTROL.STOP);
        }
        return false;
    });
}
