// Setup tab: bed-leveling grid, snapshots and comparison, auto-leveling.
import { getActivePrinterIndex, withActivePrinterQuery } from "../core/printer.js";
import { flash_message } from "../core/ui.js";
import { escapeHtml, httpErrorMessage } from "../core/util.js";

// ------------------------------------------------------------------
// Bed Level Map — shared rendering utilities
// (defined at outer scope so they work with or without the debug tab)
// ------------------------------------------------------------------

/**
 * Map a deviation value to an RGB colour.
 * Negative values shade from blue (most negative) to white (zero).
 * Positive values shade from white (zero) to red (most positive).
 * The scale is symmetric: the larger absolute extreme defines ±range.
 *
 * @param {number} val   - cell value in mm
 * @param {number} range - symmetric range (Math.max(|min|, |max|))
 * @returns {string} CSS rgb(...) colour string
 */
function bedLevelValueToColor(val, range) {
    if (range === 0) return "rgb(255,255,255)";
    const norm = Math.max(-1, Math.min(1, val / range)); // clamp to [-1, 1]
    if (norm < 0) {
        // blue → white  (t goes 0→1 as norm goes -1→0)
        const t = 1 + norm;
        const c = Math.round(t * 255);
        return `rgb(${c},${c},255)`;
    } else {
        // white → red  (t goes 0→1 as norm goes 0→1)
        const t = norm;
        const c = Math.round((1 - t) * 255);
        return `rgb(255,${c},${c})`;
    }
}

/**
 * Render the bed leveling heatmap into the specified wrapper element.
 * Draws column indices across the top and row indices down the left.
 *
 * @param {number[][]} grid     - 2-D array of mm deviation values
 * @param {number}     min      - global minimum value
 * @param {number}     max      - global maximum value
 * @param {string}     targetId - ID of wrapper element (default: "dbg-bedlevel-map-wrap")
 * @param {object}     [opts]   - optional settings
 * @param {boolean}    [opts.compact] - use smaller cells for side-by-side compare layout
 */
export function bedLevelRenderGrid(grid, min, max, targetId, opts) {
    const wrapId = targetId || "dbg-bedlevel-map-wrap";
    const compact = opts && opts.compact;
    const range = Math.max(Math.abs(min), Math.abs(max));
    const rows = grid.length;
    const cols = rows > 0 ? grid[0].length : 0;

    // Build a table: header row + one row per grid row
    const table = document.createElement("table");
    const fontSize = compact ? "0.65em" : "0.75em";
    const spacing = compact ? "2px" : "3px";
    table.style.cssText = `border-collapse:separate; border-spacing:${spacing}; font-size:${fontSize}; font-family:monospace;`;

    // Column header row
    const thead = document.createElement("thead");
    const headerRow = document.createElement("tr");
    const hdrPad = compact ? "1px 3px" : "2px 6px";
    // Empty corner cell above the row-label column
    const cornerTh = document.createElement("th");
    cornerTh.style.cssText = `padding:${hdrPad}; color:#6c757d; text-align:center;`;
    headerRow.appendChild(cornerTh);
    for (let c = 0; c < cols; c++) {
        const th = document.createElement("th");
        th.style.cssText = `padding:${hdrPad}; color:#6c757d; text-align:center;`;
        th.textContent = c;
        headerRow.appendChild(th);
    }
    thead.appendChild(headerRow);
    table.appendChild(thead);

    // Data rows — rendered bottom-to-top so Row 0 (front of printer) appears
    // at the bottom of the table and Row N-1 (back) at the top, matching
    // the view when standing in front of the printer.
    const tbody = document.createElement("tbody");
    const cellPad = compact ? "2px 3px" : "5px 8px";
    const cellRadius = compact ? "2px" : "3px";
    for (let r = rows - 1; r >= 0; r--) {
        const tr = document.createElement("tr");

        // Row label
        const rowTh = document.createElement("th");
        rowTh.style.cssText = `padding:${hdrPad}; color:#6c757d; text-align:right; white-space:nowrap;`;
        rowTh.textContent = r;
        tr.appendChild(rowTh);

        for (let c = 0; c < grid[r].length; c++) {
            const val = grid[r][c];
            const td = document.createElement("td");
            const bg = bedLevelValueToColor(val, range);
            // Choose dark or light text based on perceived luminance of background
            // For a blue-white-red palette the midpoints are light, extremes need contrast.
            const normAbs = range > 0 ? Math.abs(val) / range : 0;
            const textColor = normAbs > 0.65 ? "#ffffff" : "#212529";
            td.style.cssText = [
                `background:${bg}`,
                `color:${textColor}`,
                `padding:${cellPad}`,
                `border-radius:${cellRadius}`,
                "text-align:center",
                "white-space:nowrap",
                "cursor:default",
            ].join(";");
            const display = val >= 0 ? `+${val.toFixed(3)}` : val.toFixed(3);
            td.textContent = display;
            td.title = `Row ${r}, Col ${c}: ${display} mm`;
            tr.appendChild(td);
        }
        tbody.appendChild(tr);
    }
    table.appendChild(tbody);

    const wrap = document.getElementById(wrapId);
    if (wrap) {
        wrap.innerHTML = "";
        wrap.appendChild(table);
    }
}

// ------------------------------------------------------------------
// Bed Level Map — Setup > Tools card
// ------------------------------------------------------------------

/**
 * localStorage key (scoped per printer) and cap for bed level snapshots.
 */
function bedSnapKey() {
    return `ankerctl_bed_snapshots_p${getActivePrinterIndex()}`;
}
const BED_SNAP_MAX = 10;

/**
 * Currently loaded bed level data (set by bedLevelRead()).
 * Shape: {grid, min, max, rows, cols} or null.
 */
let _currentBedData = null;

/** Load snapshots array from localStorage. */
function bedSnapLoad() {
    try {
        return JSON.parse(localStorage.getItem(bedSnapKey()) || "[]");
    } catch (_) {
        return [];
    }
}

/** Persist snapshots array to localStorage. */
function bedSnapSave(snaps) {
    localStorage.setItem(bedSnapKey(), JSON.stringify(snaps));
}

/**
 * Add a new snapshot from bed data. Enforces BED_SNAP_MAX limit.
 * @param {{grid, min, max, rows, cols}} data
 */
function bedSnapAdd(data) {
    if (!data) return;
    const snaps = bedSnapLoad();
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const label =
        `${now.getFullYear()}/${pad(now.getMonth() + 1)}/${pad(now.getDate())} ` +
        `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
    snaps.push({ id: "snap_" + Date.now(), label, data });
    while (snaps.length > BED_SNAP_MAX) {
        snaps.shift();
    }
    bedSnapSave(snaps);
    bedSnapRefreshUI();
    flash_message("Bed map saved.", "success", 3000);
}

/**
 * Delete a snapshot by id and refresh UI.
 * @param {string} id
 */
function bedSnapDelete(id) {
    const snaps = bedSnapLoad().filter((s) => s.id !== id);
    bedSnapSave(snaps);
    bedSnapRefreshUI();
}

/**
 * Refresh both compare selects and the saved-snapshots list.
 */
function bedSnapRefreshUI() {
    const snaps = bedSnapLoad();

    // Rebuild Snapshot A select
    const selA = document.getElementById("bed-snap-a-select");
    if (selA) {
        const prevA = selA.value;
        selA.innerHTML = "";
        if (snaps.length === 0) {
            selA.innerHTML = '<option value="" disabled selected>No bed maps saved yet</option>';
        } else {
            snaps.forEach((s) => {
                const opt = document.createElement("option");
                opt.value = s.id;
                opt.textContent = s.label;
                if (s.id === prevA) opt.selected = true;
                selA.appendChild(opt);
            });
        }
    }

    // Rebuild Snapshot B select (always has "live" option first)
    const selB = document.getElementById("bed-snap-b-select");
    if (selB) {
        const prevB = selB.value;
        selB.innerHTML = '<option value="live">Read live from printer</option>';
        snaps.forEach((s) => {
            const opt = document.createElement("option");
            opt.value = s.id;
            opt.textContent = s.label;
            if (s.id === prevB) opt.selected = true;
            selB.appendChild(opt);
        });
    }

    // Rebuild saved-snapshots list
    const listEl = document.getElementById("bed-snap-list");
    if (listEl) {
        if (snaps.length === 0) {
            listEl.innerHTML = '<span class="text-muted small">No bed maps saved yet.</span>';
        } else {
            listEl.innerHTML = "";
            snaps.forEach((s) => {
                const row = document.createElement("div");
                row.className = "d-flex justify-content-between align-items-center border-bottom py-1";
                row.innerHTML =
                    `<span class="small">${escapeHtml(s.label)}</span>` +
                    `<button class="btn btn-sm btn-outline-danger bed-snap-delete-btn" ` +
                    `data-snap-id="${escapeHtml(s.id)}">` +
                    `<i class="bi bi-trash"></i></button>`;
                listEl.appendChild(row);
            });
        }
    }
}

/**
 * Compute cell-wise diff grid: B minus A.
 * Returns null if grids have mismatched dimensions.
 * @param {number[][]} gridA
 * @param {number[][]} gridB
 * @returns {number[][]|null}
 */
function bedLevelDiffGrid(gridA, gridB) {
    if (!gridA || !gridB || gridA.length !== gridB.length) return null;
    const result = [];
    for (let r = 0; r < gridA.length; r++) {
        if (gridA[r].length !== gridB[r].length) return null;
        result.push(gridA[r].map((v, c) => gridB[r][c] - v));
    }
    return result;
}

/**
 * Fetch bed level from printer and display in the Setup > Tools card.
 * Sets _currentBedData on success and enables the Save Snapshot button.
 */
async function bedLevelRead() {
    const statusEl = document.getElementById("bed-level-status");
    const gridEl = document.getElementById("bed-level-grid");
    const statsEl = document.getElementById("bed-level-stats");
    const saveBtn = document.getElementById("bed-level-save-btn");
    const readBtn = document.getElementById("bed-level-read-btn");

    if (!statusEl) return;

    statusEl.innerHTML =
        '<div class="alert alert-info py-2 small mb-0">' +
        '<span class="spinner-border spinner-border-sm me-2" role="status"></span>' +
        "Sending M420 V \u2014 waiting for printer response (up to 15 s)...</div>";
    if (gridEl) gridEl.style.display = "none";
    if (readBtn) readBtn.prop ? $(readBtn).prop("disabled", true) : (readBtn.disabled = true);

    try {
        const resp = await fetch(withActivePrinterQuery("/api/printer/bed-leveling"));
        const data = await resp.json();

        if (!resp.ok) {
            statusEl.innerHTML =
                `<div class="alert alert-danger py-2 small mb-0">` +
                `Error ${resp.status}: ${escapeHtml(data.error || "Unknown error")}</div>`;
            return;
        }

        _currentBedData = data;

        if (statsEl) {
            statsEl.innerHTML =
                `<span><strong>Min:</strong> ${data.min.toFixed(3)} mm</span>` +
                `<span><strong>Max:</strong> +${data.max.toFixed(3)} mm</span>` +
                `<span><strong>Range:</strong> ${(data.max - data.min).toFixed(3)} mm</span>` +
                `<span class="text-muted">(${data.rows}&times;${data.cols} grid)</span>`;
        }

        bedLevelRenderGrid(data.grid, data.min, data.max, "bed-level-map-wrap");

        statusEl.innerHTML = "";
        if (gridEl) gridEl.style.display = "block";
        if (saveBtn) saveBtn.disabled = false;
    } catch (err) {
        statusEl.innerHTML =
            `<div class="alert alert-danger py-2 small mb-0">` + `Request failed: ${escapeHtml(String(err))}</div>`;
    } finally {
        if (readBtn) readBtn.disabled = false;
    }
}

/**
 * Compare two bed level grids and render a 3-panel diff view.
 */
async function bedLevelCompare() {
    const statusEl = document.getElementById("bed-compare-status");
    const resultEl = document.getElementById("bed-compare-result");
    const selA = document.getElementById("bed-snap-a-select");
    const selB = document.getElementById("bed-snap-b-select");
    const diffStatsEl = document.getElementById("bed-compare-diff-stats");

    if (!statusEl) return;
    statusEl.innerHTML = "";
    if (resultEl) resultEl.style.display = "none";

    const snapIdA = selA ? selA.value : "";
    if (!snapIdA) {
        statusEl.innerHTML =
            '<div class="alert alert-warning py-2 small mb-0">Please select Bed Map A first.</div>';
        return;
    }

    const snaps = bedSnapLoad();
    const snapA = snaps.find((s) => s.id === snapIdA);
    if (!snapA) {
        statusEl.innerHTML = '<div class="alert alert-danger py-2 small mb-0">Bed Map A not found.</div>';
        return;
    }

    const snapBId = selB ? selB.value : "live";
    let dataB = null;

    if (snapBId === "live") {
        statusEl.innerHTML =
            '<div class="alert alert-info py-2 small mb-0">' +
            '<span class="spinner-border spinner-border-sm me-2" role="status"></span>' +
            "Reading live data from printer...</div>";
        try {
            const resp = await fetch(withActivePrinterQuery("/api/printer/bed-leveling"));
            const parsed = await resp.json();
            if (!resp.ok) {
                statusEl.innerHTML =
                    `<div class="alert alert-danger py-2 small mb-0">` +
                    `Printer error: ${escapeHtml(httpErrorMessage(resp, parsed))}</div>`;
                return;
            }
            dataB = parsed;
        } catch (err) {
            statusEl.innerHTML =
                `<div class="alert alert-danger py-2 small mb-0">` +
                `Request failed: ${escapeHtml(String(err))}</div>`;
            return;
        }
    } else {
        const snapB = snaps.find((s) => s.id === snapBId);
        if (!snapB) {
            statusEl.innerHTML = '<div class="alert alert-danger py-2 small mb-0">Bed Map B not found.</div>';
            return;
        }
        dataB = snapB.data;
    }

    const dataA = snapA.data;
    const diffGrid = bedLevelDiffGrid(dataA.grid, dataB.grid);

    if (!diffGrid) {
        statusEl.innerHTML =
            '<div class="alert alert-warning py-2 small mb-0">' +
            "Cannot compare: grids have different dimensions.</div>";
        return;
    }

    // Render grids — compact mode for side-by-side compare layout
    const cmpOpts = { compact: true };
    bedLevelRenderGrid(dataA.grid, dataA.min, dataA.max, "bed-compare-a-wrap", cmpOpts);
    bedLevelRenderGrid(dataB.grid, dataB.min, dataB.max, "bed-compare-b-wrap", cmpOpts);

    const diffFlat = diffGrid.flat();
    const diffMin = Math.min(...diffFlat);
    const diffMax = Math.max(...diffFlat);
    bedLevelRenderGrid(diffGrid, diffMin, diffMax, "bed-compare-diff-wrap", cmpOpts);

    // Diff stats
    if (diffStatsEl) {
        const avg = diffFlat.reduce((a, b) => a + b, 0) / diffFlat.length;
        const maxImprovement = -diffMin; // most negative diff = biggest improvement (lower deviation)
        const maxRegression = diffMax; // most positive diff = biggest regression
        diffStatsEl.innerHTML =
            `<div><strong>Avg shift:</strong> ${avg >= 0 ? "+" : ""}${avg.toFixed(3)} mm</div>` +
            `<div><strong>Max improvement:</strong> ${maxImprovement.toFixed(3)} mm</div>` +
            `<div><strong>Max regression:</strong> +${maxRegression.toFixed(3)} mm</div>`;
    }

    statusEl.innerHTML = "";
    if (resultEl) resultEl.style.display = "block";
}

async function bedLevelLoadLast() {
    const statusEl = document.getElementById("bed-level-status");
    const gridEl = document.getElementById("bed-level-grid");
    const statsEl = document.getElementById("bed-level-stats");
    const saveBtn = document.getElementById("bed-level-save-btn");

    if (!statusEl) return;
    statusEl.innerHTML =
        '<div class="alert alert-info py-2 small mb-0">' +
        '<span class="spinner-border spinner-border-sm me-2" role="status"></span>' +
        "Loading last saved map\u2026</div>";
    if (gridEl) gridEl.style.display = "none";

    try {
        const resp = await fetch(withActivePrinterQuery("/api/printer/bed-leveling/last"));
        const data = await resp.json();

        if (!resp.ok) {
            statusEl.innerHTML =
                `<div class="alert alert-warning py-2 small mb-0">` +
                `${escapeHtml(data.error || "No saved map found")}</div>`;
            return;
        }

        _currentBedData = data;

        if (statsEl) {
            const ts = data.saved_at
                ? ` &mdash; saved ${data.saved_at.replace(/(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})/, "$1-$2-$3 $4:$5:$6")}`
                : "";
            statsEl.innerHTML =
                `<span><strong>Min:</strong> ${data.min.toFixed(3)} mm</span>` +
                `<span><strong>Max:</strong> +${data.max.toFixed(3)} mm</span>` +
                `<span><strong>Range:</strong> ${(data.max - data.min).toFixed(3)} mm</span>` +
                `<span class="text-muted">(${data.rows}&times;${data.cols} grid${ts})</span>`;
        }

        bedLevelRenderGrid(data.grid, data.min, data.max, "bed-level-map-wrap");
        statusEl.innerHTML = "";
        if (gridEl) gridEl.style.display = "block";
        if (saveBtn) saveBtn.disabled = false;
    } catch (err) {
        statusEl.innerHTML =
            `<div class="alert alert-danger py-2 small mb-0">` + `Request failed: ${escapeHtml(String(err))}</div>`;
    }
}

/**
 * Auto-Leveling — state machine for polling after bed level command.
 * We listen on the MQTT WebSocket (commandType 1000) to detect completion.
 *
 * State:
 *   _waitingForBedLevel: false = idle, "heating" = saw active, "idle" = done
 */
let _waitingForBedLevel = false;
let _bedLevelPollTimeout = null;
const BED_LEVEL_TIMEOUT_MS = 10 * 60 * 1000; // 10 minutes

/**
 * Called by the MQTT message handler when commandType 1000 arrives.
 * value=0 → idle/finished, value=1 → active.
 */
export function _onMqttStateChange(value) {
    if (!_waitingForBedLevel) return;

    if (value === 1) {
        // Printer became active (heating / probing)
        _waitingForBedLevel = "active";
    } else if (value === 0 && _waitingForBedLevel === "active") {
        // Printer returned to idle after being active → leveling done
        _cancelBedLevelWait();
        const statusEl = document.getElementById("bed-level-status");
        if (statusEl) {
            statusEl.innerHTML =
                '<div class="alert alert-success py-2 small mb-0">' +
                '<span class="spinner-border spinner-border-sm me-2" role="status"></span>' +
                "Bed leveling complete — reading grid...</div>";
        }
        bedLevelRead();
    }
}

function _cancelBedLevelWait() {
    _waitingForBedLevel = false;
    if (_bedLevelPollTimeout) {
        clearTimeout(_bedLevelPollTimeout);
        _bedLevelPollTimeout = null;
    }
}

export function init() {
    // Wire up Setup > Tools bed level buttons
    $("#bed-level-read-btn").on("click", function () {
        bedLevelRead();
    });
    $("#bed-level-load-last-btn").on("click", function () {
        bedLevelLoadLast();
    });
    $("#bed-level-save-btn").on("click", function () {
        bedSnapAdd(_currentBedData);
    });
    $("#bed-compare-btn").on("click", function () {
        bedLevelCompare();
    });

    // Delegate delete buttons in snapshot list
    $(document).on("click", ".bed-snap-delete-btn", function () {
        const id = $(this).data("snap-id");
        if (id) bedSnapDelete(id);
    });

    // Initialize snapshot UI on page load
    bedSnapRefreshUI();

    /**
     * Auto-Leveling
     */
    $("#auto-level-btn").on("click", async function () {
        if (!confirm("Start Auto-Leveling? Make sure the print bed is clear.")) return;
        const btn = $(this);
        btn.prop("disabled", true).html('<i class="bi bi-hourglass-split"></i> Leveling...');
        try {
            const resp = await fetch(withActivePrinterQuery("/api/printer/autolevel"), { method: "POST" });
            if (resp.ok) {
                flash_message("Auto-Leveling started — the printer will now probe the bed.", "success");

                // Start waiting for bed leveling to complete via MQTT state changes
                _waitingForBedLevel = true;
                const statusEl = document.getElementById("bed-level-status");
                const gridEl = document.getElementById("bed-level-grid");
                if (statusEl) {
                    statusEl.innerHTML =
                        '<div class="alert alert-info py-2 small mb-0">' +
                        '<span class="spinner-border spinner-border-sm me-2" role="status"></span>' +
                        "Waiting for bed leveling to complete\u2026</div>";
                }
                if (gridEl) gridEl.style.display = "none";

                // Timeout after 10 minutes
                _bedLevelPollTimeout = setTimeout(function () {
                    if (_waitingForBedLevel) {
                        _cancelBedLevelWait();
                        if (statusEl) {
                            statusEl.innerHTML =
                                '<div class="alert alert-warning py-2 small mb-0">' +
                                'Bed leveling timed out (10 min). Click "Read" to check manually.</div>';
                        }
                    }
                }, BED_LEVEL_TIMEOUT_MS);
            } else {
                const data = await resp.json().catch(() => ({}));
                const msg = data.error ? data.error : `HTTP ${resp.status}`;
                flash_message(`Auto-Leveling failed: ${msg}`, "danger");
            }
        } catch (err) {
            flash_message(`Auto-Leveling failed: ${err}`, "danger");
        } finally {
            btn.prop("disabled", false).html('<i class="bi bi-rulers"></i> Start Auto-Level');
        }
    });
}
