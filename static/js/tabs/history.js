// History tab: print history list, filters, selection and reprint.
import { getActivePrinterIndex, withActivePrinterQuery, withPrinterQuery } from "../core/printer.js";
import { flash_message } from "../core/ui.js";
import { escapeHtml, formatDuration } from "../core/util.js";
import { buildGCodeThumbnail } from "./gcode.js";

/**
 * Print History Tab
 */
let historyOffset = 0;
let historyFilter = "active";
let historyPrinters = [];
const HISTORY_LIMIT = 25;
const selectedHistoryIds = new Set();

function historyFilterPrinterIndex() {
    if (historyFilter === "__all__" || historyFilter === "active") {
        return null;
    }
    const parsed = parseInt(historyFilter, 10);
    return Number.isFinite(parsed) ? parsed : null;
}

function historyScopeLabel() {
    if (historyFilter === "__all__") {
        return "all printers";
    }
    const scopedPrinterIndex = historyFilter === "active" ? getActivePrinterIndex() : historyFilterPrinterIndex();
    if (!Number.isFinite(scopedPrinterIndex)) {
        return historyFilter === "active" ? "the active printer" : "the selected printer";
    }
    const printer = historyPrinters.find(function (entry) {
        return Number(entry.index) === scopedPrinterIndex;
    });
    if (printer && printer.name) {
        return printer.name;
    }
    return `Printer ${scopedPrinterIndex + 1}`;
}

function updateHistoryScopeUi() {
    const clearButton = $("#history-clear");
    if (historyFilter === "__all__") {
        clearButton.attr("title", "Clear history across all printers");
    } else {
        clearButton.attr("title", `Clear history for ${historyScopeLabel()}`);
    }
}

function renderHistoryFilterDropdown(printers, activeIndex) {
    historyPrinters = printers || [];
    const wrap = $("#history-filter-wrap");
    const sel = $("#history-printer-filter");
    if (historyPrinters.length <= 1) {
        wrap.addClass("d-none");
        historyFilter = "active";
        updateHistoryScopeUi();
        return;
    }
    wrap.removeClass("d-none");
    // Rebuild options, preserving current selection
    sel.empty();
    sel.append('<option value="active">Active printer</option>');
    sel.append('<option value="__all__">All printers</option>');
    historyPrinters.forEach(function (p) {
        const label = escapeHtml(p.name || `Printer ${p.index}`);
        sel.append(`<option value="${p.index}">${label}</option>`);
    });
    sel.val(historyFilter);
    updateHistoryScopeUi();
}

function fetchAndRenderHistoryFilter() {
    fetch("/api/printers")
        .then((r) => r.json())
        .then((data) => {
            renderHistoryFilterDropdown(data.printers, data.active_index);
        })
        .catch(() => {});
}

function statusBadge(status) {
    const map = {
        started: '<span class="badge bg-primary">In Progress</span>',
        finished: '<span class="badge bg-success">Finished</span>',
        failed: '<span class="badge bg-danger">Failed</span>',
    };
    return map[status] || `<span class="badge bg-secondary">${escapeHtml(status)}</span>`;
}

function updateHistorySelectionUi() {
    const deleteButton = $("#history-delete-selected");
    const count = selectedHistoryIds.size;
    deleteButton
        .prop("disabled", count === 0)
        .html(`<i class="bi bi-trash3"></i> Delete Selected${count > 0 ? ` (${count})` : ""}`);

    const checkboxes = $(".history-select-checkbox").filter(function () {
        return !$(this).prop("disabled");
    });
    const checked = checkboxes.filter(function () {
        return $(this).prop("checked");
    });
    const selectAll = $("#history-select-all");
    if (selectAll.length) {
        const selectAllEl = selectAll.get(0);
        selectAll.prop("checked", checkboxes.length > 0 && checked.length === checkboxes.length);
        if (selectAllEl) {
            selectAllEl.indeterminate = checked.length > 0 && checked.length < checkboxes.length;
        }
    }
}

function loadHistory(append) {
    const filterParam = historyFilter === "__all__" ? "all" : historyFilter;
    fetch(
        withActivePrinterQuery(
            `/api/history?limit=${HISTORY_LIMIT}&offset=${historyOffset}&filter=${encodeURIComponent(filterParam)}`,
        ),
    )
        .then((r) => r.json())
        .then((data) => {
            const tbody = $("#history-tbody");
            if (!append) {
                tbody.empty();
                selectedHistoryIds.clear();
            }
            if (data.entries.length === 0 && !append) {
                tbody.html('<tr><td colspan="7" class="text-center text-muted py-4">No history yet</td></tr>');
            }
            data.entries.forEach((e) => {
                const started = e.started_at ? new Date(e.started_at + "Z").toLocaleString() : "-";
                const safeFilename = escapeHtml(e.filename);
                const thumbnail = buildGCodeThumbnail(e.thumbnail_url, e.filename || "History thumbnail");
                const canDelete = e.status !== "started";
                const isChecked = selectedHistoryIds.has(e.id);
                const checkboxCell = canDelete
                    ? `<input type="checkbox" class="form-check-input history-select-checkbox" data-history-id="${e.id}" ${isChecked ? "checked" : ""} aria-label="Select ${safeFilename}">`
                    : '<input type="checkbox" class="form-check-input" disabled aria-label="Cannot delete in-progress history entry">';
                const printerIndexAttr =
                    e.printer_index === null || e.printer_index === undefined
                        ? ""
                        : ` data-history-printer-index="${escapeHtml(String(e.printer_index))}"`;
                const actionCell = e.can_reprint
                    ? `<button class="btn btn-sm btn-outline-primary history-reprint-btn" data-history-id="${e.id}" data-history-name="${safeFilename}"${printerIndexAttr}>Reprint</button>`
                    : '<span class="text-muted small">-</span>';
                const printerCell = `<td class="small text-nowrap text-muted">${escapeHtml(e.printer_name || "—")}</td>`;
                const row = `<tr>
                        <td class="text-center align-middle">${checkboxCell}</td>
                        ${printerCell}
                        <td class="history-file-cell" title="${safeFilename}">
                            <div class="d-flex align-items-center gap-2">
                                ${thumbnail}
                                <div class="text-truncate" style="max-width:200px;">${safeFilename}</div>
                            </div>
                        </td>
                        <td>${statusBadge(e.status)}</td>
                        <td class="small">${started}</td>
                        <td>${formatDuration(e.duration_sec)}</td>
                        <td class="text-end">${actionCell}</td>
                    </tr>`;
                tbody.append(row);
            });
            $("#history-count").text(
                `${Math.min(historyOffset + data.entries.length, data.total)} / ${data.total} entries`,
            );
            if (historyOffset + data.entries.length < data.total) {
                $("#history-load-more").show();
            } else {
                $("#history-load-more").hide();
            }
            updateHistorySelectionUi();
        })
        .catch((err) => console.error("History load failed:", err));
}

let historyTabBtn;

export function init() {
    // Load on tab switch — use native addEventListener because Cash.js splits
    // "shown.bs.tab" at the dot and registers on event type "shown" instead of
    // the full Bootstrap event type "shown.bs.tab".
    historyTabBtn = document.querySelector('button[data-bs-target="#history"]');
    if (historyTabBtn) {
        historyTabBtn.addEventListener("shown.bs.tab", function () {
            historyOffset = 0;
            fetchAndRenderHistoryFilter();
            loadHistory(false);
        });
    }

    $("#history-printer-filter").on("change", function () {
        historyFilter = $(this).val();
        historyOffset = 0;
        updateHistoryScopeUi();
        loadHistory(false);
    });

    // When the active printer changes (navbar switch), reset filter to "active" and reload.
    document.addEventListener("printerChanged", function () {
        if ($("#history").hasClass("active")) {
            historyFilter = "active";
            historyOffset = 0;
            fetchAndRenderHistoryFilter();
            updateHistoryScopeUi();
            loadHistory(false);
        }
    });

    $("#history-load-more").on("click", function () {
        historyOffset += HISTORY_LIMIT;
        loadHistory(true);
    });

    $(document).on("change", ".history-select-checkbox", function () {
        const id = parseInt($(this).attr("data-history-id"), 10);
        if (!Number.isFinite(id)) {
            return;
        }
        if ($(this).prop("checked")) {
            selectedHistoryIds.add(id);
        } else {
            selectedHistoryIds.delete(id);
        }
        updateHistorySelectionUi();
    });

    $("#history-select-all").on("change", function () {
        const checked = $(this).prop("checked");
        $(".history-select-checkbox").each(function () {
            const checkbox = $(this);
            const id = parseInt(checkbox.attr("data-history-id"), 10);
            if (!Number.isFinite(id)) {
                return;
            }
            checkbox.prop("checked", checked);
            if (checked) {
                selectedHistoryIds.add(id);
            } else {
                selectedHistoryIds.delete(id);
            }
        });
        updateHistorySelectionUi();
    });

    $("#history-delete-selected").on("click", async function () {
        const ids = Array.from(selectedHistoryIds);
        if (!ids.length) {
            flash_message("Select one or more history entries first.", "warning");
            return;
        }
        if (!confirm(`Delete ${ids.length} selected history entr${ids.length === 1 ? "y" : "ies"}?`)) {
            return;
        }
        const btn = $(this);
        btn.prop("disabled", true);
        try {
            const resp = await fetch(withActivePrinterQuery("/api/history/delete"), {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ ids }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) {
                throw new Error(data.error || `HTTP ${resp.status}`);
            }
            selectedHistoryIds.clear();
            historyOffset = 0;
            loadHistory(false);
            flash_message(
                `Deleted ${data.deleted || 0} history entr${(data.deleted || 0) === 1 ? "y" : "ies"}.`,
                "success",
            );
        } catch (err) {
            flash_message(`Delete failed: ${err.message || err}`, "danger");
        } finally {
            btn.prop("disabled", false);
            updateHistorySelectionUi();
        }
    });

    $("#history-clear").on("click", function () {
        const clearMessage =
            historyFilter === "__all__"
                ? "Clear history across all printers?"
                : `Clear history for ${historyScopeLabel()}?`;
        if (!confirm(clearMessage)) return;
        const filterParam = historyFilter === "__all__" ? "all" : historyFilter;
        fetch(withActivePrinterQuery(`/api/history?filter=${encodeURIComponent(filterParam)}`), {
            method: "DELETE",
        }).then(() => {
            selectedHistoryIds.clear();
            historyOffset = 0;
            loadHistory(false);
            updateHistorySelectionUi();
        });
    });

    $(document).on("click", ".history-reprint-btn", async function () {
        const btn = $(this);
        const entryId = btn.attr("data-history-id");
        const entryName = btn.attr("data-history-name") || "selected file";
        const entryPrinterIndex = parseInt(btn.attr("data-history-printer-index"), 10);
        if (!entryId) {
            return;
        }
        if (!confirm(`Reprint ${entryName}?`)) {
            return;
        }
        btn.prop("disabled", true);
        try {
            let reprintUrl = `/api/history/${encodeURIComponent(entryId)}/reprint`;
            if (historyFilter === "__all__" && Number.isFinite(entryPrinterIndex)) {
                reprintUrl = withPrinterQuery(reprintUrl, entryPrinterIndex);
            } else {
                const scopedPrinterIndex = historyFilterPrinterIndex();
                if (Number.isFinite(scopedPrinterIndex)) {
                    reprintUrl = withPrinterQuery(reprintUrl, scopedPrinterIndex);
                } else {
                    reprintUrl = withActivePrinterQuery(reprintUrl);
                }
            }
            const resp = await fetch(reprintUrl, {
                method: "POST",
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) {
                throw new Error(data.error || `HTTP ${resp.status}`);
            }
            flash_message(`Reprint upload started for ${entryName}`, "success");
        } catch (err) {
            flash_message(`Reprint failed: ${err.message || err}`, "danger");
        } finally {
            btn.prop("disabled", false);
        }
    });
}
