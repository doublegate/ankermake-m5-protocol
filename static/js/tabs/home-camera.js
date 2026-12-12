// Home tab: camera state, the external camera preview, filament and timelapse status cards.
import { getActivePrinterIndex, withActivePrinterQuery } from "../core/printer.js";
import { flash_message } from "../core/ui.js";
import {
    PRINT_STATE,
    _currentPrintState,
    _filamentStatus,
    _timelapseRuntime,
    applyRuntimeState,
    videoEnabled,
} from "./home.js";

export const _cameraState = {
    source: "printer",
    effectiveSource: null,
    printerSupported: false,
    featureAvailable: false,
    detail: null,
    externalName: null,
    externalConfigured: false,
    externalRefreshSec: 3,
    externalStreamPreview: false,
    previewError: null,
};

let _externalCameraPreviewTimer = null;
let _externalCameraPreviewToken = 0;
let _externalCameraPreviewObjectUrl = null;
export let _externalCameraPreviewEnabled = false;
let _externalCameraPreviewContextKey = null;
let _externalCameraPreviewStreamActive = false;

function setFilamentState(label, detail = null, detailTone = null) {
    const el = $("#filament-state");
    const detailEl = $("#filament-state-detail");
    if (!el.length) {
        return;
    }

    const value = String(label || "Unknown");
    el.text(value);
    el.removeClass("text-success text-warning text-danger text-muted");
    if (value === "Not Loaded") {
        el.addClass("text-danger");
    } else if (value === "Changing") {
        el.addClass("text-warning");
    } else if (/loaded$/i.test(value)) {
        el.addClass("text-success");
    } else {
        el.addClass("text-muted");
    }

    if (detailEl.length) {
        const detailText = String(detail || "").trim();
        detailEl.removeClass("d-none text-danger text-warning text-muted text-success");
        detailEl.text(detailText);
        detailEl.toggleClass("d-none", !detailText);
        if (detailText) {
            detailEl.addClass(`text-${detailTone || "muted"}`);
        }
    }
}

export function renderFilamentStatus() {
    const pausedForFilament = _currentPrintState === PRINT_STATE.PAUSED && !!_filamentStatus.pauseReason;
    const unverifiedFilamentState =
        _currentPrintState !== PRINT_STATE.PRINTING &&
        _currentPrintState !== PRINT_STATE.PAUSED &&
        _filamentStatus.label === "Loaded" &&
        !_filamentStatus.issue;
    let label = _filamentStatus.label || "Unknown";
    let detail = _filamentStatus.detail || null;
    let detailTone = "muted";

    if (unverifiedFilamentState) {
        label = "Unknown";
        detail = detail || "Filament presence cannot be confirmed until the printer starts printing.";
        detailTone = "muted";
    }
    if (label === "Loaded") {
        label = _filamentStatus.materialLabel
            ? `${_filamentStatus.materialLabel} - Loaded`
            : "Unknown Filament loaded";
    }
    if (!detail && pausedForFilament && _filamentStatus.label === "Loaded") {
        detail = "Filament loaded. Resume the print when ready.";
        detailTone = "success";
    }
    if (!detail && pausedForFilament) {
        detail = `Paused: ${_filamentStatus.pauseReason}`;
        detailTone = "warning";
    }
    if (_filamentStatus.issue === "runout") {
        detailTone = pausedForFilament ? "warning" : "danger";
    } else if (label === "Changing") {
        detailTone = "warning";
    } else if (label === "Loaded" && detail) {
        detailTone = "success";
    }

    setFilamentState(label, detail, detailTone);
}

export function renderTimelapseRuntimeStatus() {
    const el = $("#timelapse-runtime-detail");
    if (!el.length) {
        return;
    }

    const detailText = String(_timelapseRuntime.detail || "").trim();
    el.removeClass("d-none text-warning text-muted text-success");
    el.text(detailText);

    if (!detailText) {
        el.addClass("d-none");
        return;
    }

    if (_timelapseRuntime.recovering) {
        el.addClass("text-warning");
    } else if (_timelapseRuntime.capturing) {
        el.addClass("text-success");
    } else {
        el.addClass("text-muted");
    }
}

export function renderTimelapseControls() {
    const startBtn = $("#timelapse-control-start");
    const pauseBtn = $("#timelapse-control-pause");
    const resumeBtn = $("#timelapse-control-resume");
    const stopBtn = $("#timelapse-control-stop");
    const statusEl = $("#timelapse-control-status");

    if (!startBtn.length || !pauseBtn.length || !resumeBtn.length || !stopBtn.length || !statusEl.length) {
        return;
    }

    const printActive =
        _currentPrintState === PRINT_STATE.CALIBRATING ||
        _currentPrintState === PRINT_STATE.PENDING_START ||
        _currentPrintState === PRINT_STATE.PRINTING ||
        _currentPrintState === PRINT_STATE.PAUSED;
    const canStart = printActive && !_timelapseRuntime.capturing;
    const canPause = _timelapseRuntime.capturing && !_timelapseRuntime.paused;
    const canResume = _timelapseRuntime.capturing && _timelapseRuntime.manualPaused;
    const canStop = _timelapseRuntime.capturing || _timelapseRuntime.activeCapture;

    startBtn.prop("disabled", !canStart);
    pauseBtn.prop("disabled", !canPause);
    resumeBtn.prop("disabled", !canResume);
    stopBtn.prop("disabled", !canStop);

    let message = "Use these controls to start, pause, resume, or stop timelapse capture for the active print.";
    if (_timelapseRuntime.promptStart && !_timelapseRuntime.capturing) {
        message =
            "An active print is waiting for timelapse confirmation. Use Start or the action card to begin capture.";
    } else if (_timelapseRuntime.recovering) {
        message = "Timelapse is recovering the camera stream.";
    } else if (_timelapseRuntime.capturing && _timelapseRuntime.paused) {
        message =
            _timelapseRuntime.pauseReason === "manual"
                ? "Timelapse is paused manually."
                : `Timelapse is paused: ${_timelapseRuntime.detail || "capture is waiting to resume."}`;
    } else if (_timelapseRuntime.capturing) {
        message = "Timelapse capture is running for the active print.";
    } else if (_timelapseRuntime.activeCapture) {
        message = "Timelapse frames are still saved for this print, but capture is not actively running.";
    } else if (!printActive) {
        message = "Start a print to enable manual timelapse controls.";
    }

    statusEl.text(message);
}

export function renderTimelapseActionCard() {
    const card = document.getElementById("timelapse-action-card");
    const title = document.getElementById("timelapse-action-title");
    const detail = document.getElementById("timelapse-action-detail");
    const startBtn = document.getElementById("timelapse-action-start");
    const dismissBtn = document.getElementById("timelapse-action-dismiss");
    if (!card || !title || !detail || !startBtn || !dismissBtn) {
        return;
    }

    if (!_timelapseRuntime.promptStart || _timelapseRuntime.capturing) {
        card.style.display = "none";
        return;
    }

    const fileName = String(_timelapseRuntime.promptFilename || "this print").trim() || "this print";
    const frameCount = Number(_timelapseRuntime.resumeFrameCount || 0);
    const canResume = !!_timelapseRuntime.resumeAvailable && frameCount > 0;
    title.textContent = canResume ? "Resume timelapse for active print" : "Start timelapse for active print";
    detail.textContent = canResume
        ? `${fileName} already has ${frameCount} saved frame${frameCount === 1 ? "" : "s"}. Continue or dismiss this pending capture.`
        : `${fileName} is already printing. Continue or dismiss timelapse capture for this print.`;
    startBtn.textContent = canResume ? "Continue Timelapse" : "Start Timelapse";
    card.style.display = "";
}

export async function sendTimelapseCurrentAction(endpoint, successMessage) {
    const resp = await fetch(withActivePrinterQuery(endpoint), { method: "POST" });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
        throw new Error(data.error || `HTTP ${resp.status}`);
    }
    applyRuntimeState(data);
    if (successMessage) {
        flash_message(successMessage, "success", 4000);
    }
}

export function applyCameraRuntimeState(camera) {
    if (!camera || typeof camera !== "object") {
        return;
    }
    _cameraState.source = String(camera.source || _cameraState.source || "printer");
    _cameraState.effectiveSource = camera.effective_source || null;
    _cameraState.printerSupported = !!camera.printer_supported;
    _cameraState.featureAvailable = !!camera.feature_available;
    _cameraState.detail = camera.detail || null;
    _cameraState.externalName = camera.external_name || null;
    _cameraState.externalConfigured = !!camera.external_configured;
    _cameraState.externalRefreshSec = Math.max(1, Number(camera.external_refresh_sec || 3));
    _cameraState.externalStreamPreview = !!camera.external_stream_preview;
    _cameraState.previewError = null;
    renderCameraUi();
}

function renderCameraStatusText() {
    let detail = String(_cameraState.detail || "").trim();
    if (_cameraState.effectiveSource === "external" && !_externalCameraPreviewEnabled) {
        const disabledDetail = "External camera preview is disabled. Click Enable Preview to start live view.";
        detail = detail ? `${detail} ${disabledDetail}` : disabledDetail;
    }
    if (_cameraState.previewError && _cameraState.effectiveSource === "external") {
        const previewDetail = `Preview error: ${_cameraState.previewError}`;
        detail = detail ? `${detail} ${previewDetail}` : previewDetail;
    }
    if (_cameraState.effectiveSource === "printer" && typeof videoEnabled !== "undefined" && !videoEnabled) {
        detail = detail
            ? `${detail} Enable printer video to start live view.`
            : "Enable printer video to start live view.";
    }

    const status = $("#camera-source-status");
    status
        .text(detail || "No camera source selected.")
        .toggleClass("text-danger", !!_cameraState.previewError && _cameraState.effectiveSource === "external")
        .toggleClass("text-muted", !(_cameraState.previewError && _cameraState.effectiveSource === "external"));
}

function stopExternalCameraPreview(resetImage = true) {
    _externalCameraPreviewToken += 1;
    if (_externalCameraPreviewTimer) {
        clearTimeout(_externalCameraPreviewTimer);
        _externalCameraPreviewTimer = null;
    }
    if (_externalCameraPreviewObjectUrl) {
        URL.revokeObjectURL(_externalCameraPreviewObjectUrl);
        _externalCameraPreviewObjectUrl = null;
    }
    const img = document.getElementById("external-camera-preview");
    if (img) {
        img.onload = null;
        img.onerror = null;
        if (_externalCameraPreviewStreamActive) {
            img.src = "";
            _externalCameraPreviewStreamActive = false;
        } else if (resetImage) {
            img.src = "/static/img/load-screen.svg";
        }
    }
}

export function setExternalCameraPreviewEnabled(enabled) {
    _externalCameraPreviewEnabled = !!enabled;
    if (!_externalCameraPreviewEnabled) {
        _cameraState.previewError = null;
    }
    renderCameraUi();
}

// Setup's camera-source switch sets the flag without rendering: the settings save that follows
// re-renders the camera UI.
export function setExternalCameraPreviewFlag(enabled) {
    _externalCameraPreviewEnabled = enabled;
}

function ensureExternalCameraControls() {
    const printerControls = $("#printer-camera-controls");
    let controls = $("#external-camera-controls");

    if (!controls.length && printerControls.length) {
        controls = $(`
                <div id="external-camera-controls" class="d-none mt-2">
                    <div class="row g-2"></div>
                </div>
            `);
        controls.insertAfter(printerControls);
    }

    if (!controls.length) {
        return $();
    }

    let row = controls.find(".row.g-2").first();
    if (!row.length) {
        row = $('<div class="row g-2"></div>');
        controls.append(row);
    }

    if (!controls.find("#external-preview-toggle").length) {
        const toggleCol = $(`
                <div class="col-6">
                    <button class="w-100 btn btn-secondary camera-control-btn external-preview-toggle" id="external-preview-toggle" aria-pressed="false">
                        <i class="bi bi-camera-video"></i> Enable Preview
                    </button>
                </div>
            `);
        const snapshotCol = row.find("#snapshot-btn-secondary").closest(".col-6");
        if (snapshotCol.length) {
            toggleCol.insertBefore(snapshotCol);
        } else {
            row.append(toggleCol);
        }
    }

    if (!controls.find("#snapshot-btn-secondary").length) {
        row.append(`
                <div class="col-6">
                    <button class="w-100 btn btn-secondary camera-control-btn" id="snapshot-btn-secondary" title="Download Snapshot">
                        <i class="bi bi-camera"></i> Snapshot
                    </button>
                </div>
            `);
    }

    return controls;
}

function renderExternalCameraPreviewToggle() {
    ensureExternalCameraControls();
    const buttons = $(".external-preview-toggle");
    if (!buttons.length) {
        return;
    }
    if (_externalCameraPreviewEnabled) {
        buttons.html('<i class="bi bi-camera-video-off"></i> Disable Preview').attr("aria-pressed", "true");
    } else {
        buttons.html('<i class="bi bi-camera-video"></i> Enable Preview').attr("aria-pressed", "false");
    }
}

function scheduleExternalCameraPreview(delayMs) {
    if (_cameraState.effectiveSource !== "external" || !_externalCameraPreviewEnabled) {
        return;
    }
    _externalCameraPreviewStreamActive = false;
    if (_externalCameraPreviewTimer) {
        clearTimeout(_externalCameraPreviewTimer);
    }
    _externalCameraPreviewTimer = setTimeout(
        function () {
            const img = document.getElementById("external-camera-preview");
            if (!img || _cameraState.effectiveSource !== "external") {
                return;
            }
            const token = _externalCameraPreviewToken;
            const refreshMs = Math.max(1000, Math.round(_cameraState.externalRefreshSec * 1000));
            const startedAt = Date.now();
            const scheduleNext = function () {
                const elapsedMs = Date.now() - startedAt;
                scheduleExternalCameraPreview(Math.max(0, refreshMs - elapsedMs));
            };
            fetch(
                `/api/camera/frame?printer_index=${encodeURIComponent(getActivePrinterIndex())}&ts=${Date.now()}`,
                {
                    cache: "no-store",
                },
            )
                .then(async (resp) => {
                    if (!resp.ok) {
                        const data = await resp.json().catch(() => ({}));
                        throw new Error(data.error || `External camera preview failed (HTTP ${resp.status})`);
                    }
                    return resp.blob();
                })
                .then((blob) => {
                    if (token !== _externalCameraPreviewToken) {
                        return;
                    }
                    const nextUrl = URL.createObjectURL(blob);
                    img.onload = function () {
                        if (token !== _externalCameraPreviewToken) {
                            URL.revokeObjectURL(nextUrl);
                            return;
                        }
                        if (_externalCameraPreviewObjectUrl) {
                            URL.revokeObjectURL(_externalCameraPreviewObjectUrl);
                        }
                        _externalCameraPreviewObjectUrl = nextUrl;
                        _cameraState.previewError = null;
                        renderCameraStatusText();
                        scheduleNext();
                    };
                    img.onerror = function () {
                        URL.revokeObjectURL(nextUrl);
                        if (token !== _externalCameraPreviewToken) {
                            return;
                        }
                        _cameraState.previewError =
                            "The external camera returned a frame that could not be displayed.";
                        renderCameraStatusText();
                        scheduleNext();
                    };
                    img.src = nextUrl;
                })
                .catch((err) => {
                    if (token !== _externalCameraPreviewToken) {
                        return;
                    }
                    _cameraState.previewError = err && err.message ? err.message : String(err);
                    renderCameraStatusText();
                    scheduleNext();
                });
        },
        Math.max(0, delayMs || 0),
    );
}

function startExternalCameraStreamPreview() {
    const img = document.getElementById("external-camera-preview");
    if (!img || _cameraState.effectiveSource !== "external" || !_externalCameraPreviewEnabled) {
        return;
    }
    const token = _externalCameraPreviewToken;
    const streamUrl = `/api/camera/stream?printer_index=${encodeURIComponent(getActivePrinterIndex())}&ts=${Date.now()}`;
    _externalCameraPreviewStreamActive = true;
    img.onload = function () {
        if (token !== _externalCameraPreviewToken) {
            return;
        }
        _cameraState.previewError = null;
        renderCameraStatusText();
    };
    img.onerror = function () {
        if (token !== _externalCameraPreviewToken) {
            return;
        }
        _externalCameraPreviewStreamActive = false;
        _cameraState.previewError = "External camera live stream ended; falling back to snapshot preview.";
        renderCameraStatusText();
        scheduleExternalCameraPreview(1000);
    };
    img.src = streamUrl;
}

export function renderCameraUi() {
    const select = $("#camera-source-select");
    if (select.length) {
        const printerOption = select.find('option[value="printer"]');
        printerOption.prop("disabled", !_cameraState.printerSupported && _cameraState.source !== "printer");
        select.val(_cameraState.source || "printer");
    }

    renderExternalCameraPreviewToggle();
    renderCameraStatusText();

    const printerMode = _cameraState.effectiveSource === "printer";
    const externalMode = _cameraState.effectiveSource === "external";
    const externalPreviewKey = externalMode
        ? `${getActivePrinterIndex()}:${_cameraState.externalName || ""}:${_cameraState.externalStreamPreview ? "stream" : "frames"}`
        : null;

    if (!printerMode) {
        $("#vplayer").hide();
    }
    $("#external-camera-container").toggle(externalMode);
    const externalPreviewVisible = externalMode && _externalCameraPreviewEnabled;
    $("#external-camera-preview")
        .toggleClass("d-block", externalPreviewVisible)
        .toggleClass("d-none", !externalPreviewVisible);
    $("#camera-unavailable").toggle(!printerMode && !externalMode);

    $("#printer-camera-controls").toggle(printerMode || externalMode);
    $("#light-on-col, #light-off-col")
        .toggle(printerMode || externalMode)
        .toggleClass("col-6", printerMode || externalMode);
    $("#printer-video-toggle-col, #printer-snapshot-col").toggle(printerMode);
    $("#printer-camera-quality-wrap").toggle(printerMode);
    ensureExternalCameraControls().toggleClass("d-none", !externalMode);

    if (externalMode && _externalCameraPreviewEnabled) {
        if (_externalCameraPreviewContextKey !== externalPreviewKey) {
            stopExternalCameraPreview(false);
            _externalCameraPreviewContextKey = externalPreviewKey;
            if (_cameraState.externalStreamPreview) {
                startExternalCameraStreamPreview();
            } else {
                scheduleExternalCameraPreview(0);
            }
        }
    } else {
        stopExternalCameraPreview(!externalMode);
        _externalCameraPreviewContextKey = null;
    }
}
