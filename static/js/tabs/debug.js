// Debug tab (only rendered in dev mode): state, simulation, services, logs.
import { getActivePrinterIndex } from "../core/printer.js";
import { flash_message } from "../core/ui.js";
import { escapeHtml, httpErrorMessage, whenVisible } from "../core/util.js";
import { bedLevelRenderGrid } from "./bedlevel.js";



export function init() {
    /**
     * Debug Tab Logic
     * Only initialised when the debug tab element is present (ANKERCTL_DEV_MODE=true).
     */
    if ($("#debug").length) {
        // ------------------------------------------------------------------
        // Helpers
        // ------------------------------------------------------------------

        /**
         * Build a Bootstrap table.table-sm.table-dark with key-value rows.
         * Values are colour-coded: true=success, false=danger, null=muted.
         * @param {string} title
         * @param {Object} obj
         * @returns {HTMLElement} card element
         */
        function renderSection(title, obj) {
            const card = document.createElement("div");
            card.className = "card border-secondary mb-3";

            const header = document.createElement("div");
            header.className = "card-header small fw-semibold";
            header.textContent = title;
            card.appendChild(header);

            const table = document.createElement("table");
            table.className = "table table-sm table-dark mb-0";

            const tbody = document.createElement("tbody");
            Object.entries(obj).forEach(([key, value]) => {
                const tr = document.createElement("tr");

                const tdKey = document.createElement("td");
                tdKey.className = "text-muted small w-50";
                tdKey.textContent = key;

                const tdVal = document.createElement("td");
                tdVal.className = "small font-monospace";

                if (value === true) {
                    tdVal.innerHTML = '<span class="text-success">true</span>';
                } else if (value === false) {
                    tdVal.innerHTML = '<span class="text-danger">false</span>';
                } else if (value === null || value === undefined) {
                    tdVal.innerHTML = '<span class="text-muted">null</span>';
                } else {
                    tdVal.textContent = String(value);
                }

                tr.appendChild(tdKey);
                tr.appendChild(tdVal);
                tbody.appendChild(tr);
            });

            table.appendChild(tbody);
            card.appendChild(table);
            return card;
        }

        // ------------------------------------------------------------------
        // State Inspector
        // ------------------------------------------------------------------

        async function dbgRefreshState() {
            try {
                const resp = await fetch("/api/debug/state");
                if (!resp.ok) {
                    const data = await resp.json().catch(() => ({}));
                    document.getElementById("dbg-state-tables").textContent = `Error: ${httpErrorMessage(resp, data)}`;
                    return;
                }
                const data = await resp.json();

                const container = document.getElementById("dbg-state-tables");
                container.innerHTML = "";

                // Top-level scalar values (e.g. debug_logging)
                const scalars = {};
                Object.entries(data).forEach(([key, val]) => {
                    if (typeof val !== "object" || val === null) {
                        scalars[key] = val;
                    }
                });
                if (Object.keys(scalars).length > 0) {
                    container.appendChild(renderSection("General", scalars));
                }

                // Nested objects rendered as separate tables
                Object.entries(data).forEach(([key, val]) => {
                    if (typeof val === "object" && val !== null) {
                        container.appendChild(renderSection(key.charAt(0).toUpperCase() + key.slice(1), val));
                    }
                });

                // Sync controls checkbox
                if (data.debug_logging !== undefined) {
                    $("#dbg-log-mqtt").prop("checked", data.debug_logging);
                }
            } catch (err) {
                document.getElementById("dbg-state-tables").textContent = "Error fetching state: " + err;
            }
        }

        document.getElementById("dbg-refresh-state").addEventListener("click", dbgRefreshState);

        // ------------------------------------------------------------------
        // Printer Reports
        // ------------------------------------------------------------------

        async function dbgLoadPrinterReport(name, buttonEl = null) {
            const metaEl = document.getElementById("dbg-printer-report-meta");
            const contentEl = document.getElementById("dbg-printer-report-content");
            if (!metaEl || !contentEl) {
                return;
            }

            $(".dbg-printer-report-btn").removeClass("active");
            if (buttonEl) {
                $(buttonEl).addClass("active");
            }

            metaEl.textContent = `Loading ${name}...`;
            contentEl.textContent = "Reading printer report...";

            const resp = await fetch(`/api/debug/printer-report/${encodeURIComponent(name)}`);
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) {
                throw new Error(data.error || `HTTP ${resp.status}`);
            }

            const reportText = data.cleaned_output || data.raw_output || "(empty report)";
            contentEl.textContent = reportText;
            metaEl.textContent = `${data.label || name} · ${data.gcode || ""} · ${data.chunk_count || 0} chunk(s)`;
        }

        $(".dbg-printer-report-btn").on("click", async function () {
            const btn = this;
            const reportName = btn.getAttribute("data-report");
            try {
                await dbgLoadPrinterReport(reportName, btn);
            } catch (err) {
                const metaEl = document.getElementById("dbg-printer-report-meta");
                const contentEl = document.getElementById("dbg-printer-report-content");
                if (metaEl) {
                    metaEl.textContent = `Error loading ${reportName}`;
                }
                if (contentEl) {
                    contentEl.textContent = String(err.message || err);
                }
            }
        });

        const dbgReportsTab = document.getElementById("dbg-reports-tab");
        if (dbgReportsTab) {
            dbgReportsTab.addEventListener("shown.bs.tab", function () {
                const activeBtn = document.querySelector(".dbg-printer-report-btn.active");
                const firstBtn = activeBtn || document.querySelector(".dbg-printer-report-btn[data-report='settings']");
                if (firstBtn) {
                    firstBtn.click();
                }
            });
        }

        // Auto-refresh state while the inspector sub-tab is active
        const dbgInspectorTab = document.getElementById("dbg-inspector-tab");
        let dbgStateInterval = null;
        if (dbgInspectorTab) {
            dbgInspectorTab.addEventListener("shown.bs.tab", function () {
                dbgRefreshState();
                dbgStateInterval = setInterval(whenVisible(dbgRefreshState), 3000);
            });
            dbgInspectorTab.addEventListener("hidden.bs.tab", function () {
                if (dbgStateInterval) {
                    clearInterval(dbgStateInterval);
                    dbgStateInterval = null;
                }
            });
        }

        // Also refresh when the top-level Debug tab itself is shown
        const mainDebugTabBtn = document.getElementById("debug-tab");
        if (mainDebugTabBtn) {
            mainDebugTabBtn.addEventListener("shown.bs.tab", function () {
                dbgRefreshState();
            });
        }

        // ------------------------------------------------------------------
        // Controls
        // ------------------------------------------------------------------

        $("#dbg-log-mqtt").on("change", async function () {
            const enabled = $(this).is(":checked");
            await fetch("/api/debug/config", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ debug_logging: enabled }),
            });
            dbgRefreshState();
        });

        // ------------------------------------------------------------------
        // Simulation
        // ------------------------------------------------------------------

        async function dbgSimEvent(type, payload) {
            try {
                await fetch("/api/debug/simulate", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ type: type, payload: payload }),
                });
                dbgRefreshState();
            } catch (err) {
                flash_message("Sim failed: " + err, "danger");
            }
        }

        document.getElementById("dbg-sim-start").addEventListener("click", function () {
            dbgSimEvent("start", { filename: "debug_test.gcode" });
        });
        document.getElementById("dbg-sim-finish").addEventListener("click", function () {
            dbgSimEvent("finish", { filename: "debug_test.gcode" });
        });
        document.getElementById("dbg-sim-fail").addEventListener("click", function () {
            dbgSimEvent("fail", { filename: "debug_test.gcode" });
        });

        // Progress slider
        const progressSlider = document.getElementById("dbg-sim-progress-slider");
        const progressValue = document.getElementById("dbg-sim-progress-value");
        if (progressSlider) {
            progressSlider.addEventListener("input", function () {
                progressValue.textContent = this.value + "%";
            });
        }
        document.getElementById("dbg-sim-progress-btn").addEventListener("click", function () {
            const pct = progressSlider ? parseInt(progressSlider.value, 10) : 50;
            dbgSimEvent("progress", {
                progress: pct,
                filename: "debug_test.gcode",
                elapsed: 120,
                remaining: 60,
            });
        });

        // Temperature buttons
        $(".dbg-sim-temp").on("click", function () {
            const btn = $(this);
            dbgSimEvent("temperature", {
                temp_type: btn.data("temp-type"),
                current: parseInt(btn.data("current"), 10),
                target: parseInt(btn.data("target"), 10),
            });
        });

        // Speed button
        document.getElementById("dbg-sim-speed").addEventListener("click", function () {
            dbgSimEvent("speed", { speed: 250 });
        });

        // Layer button
        document.getElementById("dbg-sim-layer").addEventListener("click", function () {
            dbgSimEvent("layer", { current_layer: 42, total_layers: 200 });
        });

        // ------------------------------------------------------------------
        // Services Health Dashboard
        // ------------------------------------------------------------------

        /**
         * Return a Bootstrap badge colour class for a service state name.
         * @param {string} state
         * @returns {string}
         */
        function serviceStateClass(state) {
            switch (state) {
                case "Running":
                    return "bg-success";
                case "Starting":
                case "Stopping":
                    return "bg-warning text-dark";
                default:
                    return "bg-secondary";
            }
        }

        async function dbgRefreshServices() {
            try {
                const resp = await fetch("/api/debug/services");
                if (!resp.ok) {
                    const data = await resp.json().catch(() => ({}));
                    $("#dbg-services-grid").html(
                        `<div class="col-12 text-danger small">Error: ${escapeHtml(httpErrorMessage(resp, data))}</div>`,
                    );
                    return;
                }
                const data = await resp.json();
                const grid = $("#dbg-services-grid");
                grid.empty();

                // Determine if a print is currently active (for restart warning)
                let isPrinting = false;
                try {
                    const stateResp = await fetch("/api/debug/state");
                    if (stateResp.ok) {
                        const stateData = await stateResp.json();
                        isPrinting = !!(stateData.print && stateData.print.active);
                    }
                } catch (_) {
                    /* ignore */
                }

                Object.entries(data.services).forEach(([name, svc]) => {
                    const badgeClass = serviceStateClass(svc.state);
                    let savedTestHtml = "";
                    if (name === "pppp") {
                        const saved = JSON.parse(localStorage.getItem("pppp_test_result") || "null");
                        if (saved) {
                            const ok = saved.result === "ok";
                            const secs = Math.round((Date.now() - saved.ts) / 1000);
                            const agoStr =
                                secs < 60
                                    ? `${secs}s`
                                    : secs < 3600
                                      ? `${Math.round(secs / 60)}m`
                                      : `${Math.round(secs / 3600)}h`;
                            savedTestHtml = `<span class="${ok ? "text-success" : "text-danger"}">
                                <i class="bi-${ok ? "check-circle" : "x-circle"}"></i>
                                Last result: ${ok ? "ok" : "fail"} <span class="text-muted">(${agoStr} ago)</span>
                            </span>`;
                        }
                    }
                    const card = $(`<div class="col-md-6 col-lg-4">
                        <div class="card border-secondary h-100">
                            <div class="card-header d-flex justify-content-between align-items-center small">
                                <strong>${escapeHtml(name)}</strong>
                                <span class="badge ${badgeClass}">${escapeHtml(svc.state)}</span>
                            </div>
                            <div class="card-body p-2">
                                <div class="small text-muted mb-1">
                                    <span class="me-2">Type: <code>${escapeHtml(svc.type)}</code></span>
                                </div>
                                <div class="small text-muted mb-2">
                                    <span class="me-2">Refs: ${svc.refs}</span>
                                    <span>Wanted: <span class="${svc.wanted ? "text-success" : "text-danger"}">${svc.wanted}</span></span>
                                </div>
                                <div class="d-grid gap-1">
                                    <button class="btn btn-sm btn-outline-warning w-100 dbg-restart-svc"
                                        data-svc-name="${escapeHtml(name)}"
                                        data-is-printing="${isPrinting}">
                                        <i class="bi-arrow-clockwise"></i> Restart
                                    </button>
                                    ${
                                        name === "pppp"
                                            ? `<button class="btn btn-sm btn-outline-info w-100 dbg-test-svc"
                                        data-svc-name="${escapeHtml(name)}">
                                        <i class="bi-wifi"></i> Test
                                    </button>
                                    <div class="dbg-test-result small text-center" data-svc-name="${escapeHtml(name)}">${savedTestHtml}</div>`
                                            : ""
                                    }
                                </div>
                            </div>
                        </div>
                    </div>`);
                    grid.append(card);
                });

                const ts = new Date().toLocaleTimeString();
                $("#dbg-services-refresh-indicator").text(`Last updated: ${ts}`);
            } catch (err) {
                $("#dbg-services-grid").html(
                    `<div class="col-12 text-danger small">Error: ${escapeHtml(String(err))}</div>`,
                );
            }
        }

        // Restart button handler (delegated)
        $(document).on("click", ".dbg-restart-svc", async function () {
            const name = $(this).data("svc-name");
            const isPrinting = $(this).data("is-printing");
            const printWarning = isPrinting
                ? "\n\nWarning: A print is currently active. Restarting may interrupt it."
                : "";
            if (!confirm(`Restart service "${name}"?${printWarning}`)) return;

            try {
                const resp = await fetch(`/api/debug/services/${encodeURIComponent(name)}/restart`, {
                    method: "POST",
                });
                if (resp.ok) {
                    flash_message(`Service "${name}" restarting...`, "info");
                    setTimeout(dbgRefreshServices, 1500);
                    setTimeout(dbgRefreshServices, 3500);
                } else {
                    const data = await resp.json().catch(() => ({}));
                    flash_message(`Restart failed: ${httpErrorMessage(resp, data)}`, "danger");
                }
            } catch (err) {
                flash_message(`Restart failed: ${err}`, "danger");
            }
        });

        // Test button handler (delegated) — currently only supports "pppp"
        $(document).on("click", ".dbg-test-svc", async function () {
            const name = $(this).data("svc-name");
            const resultDiv = $(`.dbg-test-result[data-svc-name="${name}"]`);
            $(this).prop("disabled", true).html('<i class="bi-hourglass-split"></i> Testing...');
            resultDiv.html('<span class="text-muted">running...</span>');
            try {
                const resp = await fetch(`/api/debug/services/${encodeURIComponent(name)}/test`, {
                    method: "POST",
                });
                const data = await resp.json();
                if (resp.ok) {
                    const ok = data.result === "ok";
                    localStorage.setItem(
                        "pppp_test_result",
                        JSON.stringify({ result: ok ? "ok" : "fail", ts: Date.now() }),
                    );
                    resultDiv.html(`<span class="${ok ? "text-success" : "text-danger"}">
                        <i class="bi-${ok ? "check-circle" : "x-circle"}"></i>
                        Last result: ${ok ? "ok" : "fail"} <span class="text-muted">(just now)</span>
                    </span>`);
                    // Immediately reflect result in the main PPPP badge
                    if (ok) {
                        $("#badge-pppp")
                            .removeClass("text-bg-danger text-bg-warning text-bg-secondary")
                            .addClass("text-bg-success");
                    } else {
                        $("#badge-pppp")
                            .removeClass("text-bg-success text-bg-warning text-bg-secondary")
                            .addClass("text-bg-danger");
                    }
                } else {
                    resultDiv.html(`<span class="text-danger small">${escapeHtml(httpErrorMessage(resp, data))}</span>`);
                }
            } catch (err) {
                resultDiv.html(`<span class="text-danger small">${escapeHtml(String(err))}</span>`);
            } finally {
                $(this).prop("disabled", false).html('<i class="bi-wifi"></i> Test');
            }
        });

        document.getElementById("dbg-refresh-services").addEventListener("click", dbgRefreshServices);

        // Auto-refresh when the services pill is active
        const dbgServicesTab = document.getElementById("dbg-services-tab");
        let dbgServicesInterval = null;
        if (dbgServicesTab) {
            dbgServicesTab.addEventListener("shown.bs.tab", function () {
                dbgRefreshServices();
                dbgServicesInterval = setInterval(whenVisible(dbgRefreshServices), 5000);
            });
            dbgServicesTab.addEventListener("hidden.bs.tab", function () {
                if (dbgServicesInterval) {
                    clearInterval(dbgServicesInterval);
                    dbgServicesInterval = null;
                }
            });
        }

        // ------------------------------------------------------------------
        // Log Viewer (enhanced)
        // ------------------------------------------------------------------

        let _rawLogLines = [];

        const dbgLogFileSelect = $("#dbg-log-file");
        const dbgLogContent = document.getElementById("dbg-log-content");
        const dbgLogPre = document.getElementById("dbg-log-pre");
        const dbgLogLevelFilter = document.getElementById("dbg-log-level");
        const dbgLogSearch = document.getElementById("dbg-log-search");
        const dbgLogCount = document.getElementById("dbg-log-count");
        const dbgLogAutoRefresh = document.getElementById("dbg-log-autorefresh");
        const dbgLogLinesInput = document.getElementById("dbg-log-lines");
        let dbgLogRefreshInterval = null;

        // Restore persisted viewer height from localStorage
        const _savedLogHeight = localStorage.getItem("dbg_log_height");
        if (_savedLogHeight && dbgLogPre) {
            dbgLogPre.style.height = _savedLogHeight;
        }

        // Persist viewer height on resize via ResizeObserver
        if (dbgLogPre && typeof ResizeObserver !== "undefined") {
            new ResizeObserver(function () {
                localStorage.setItem("dbg_log_height", dbgLogPre.style.height || dbgLogPre.offsetHeight + "px");
            }).observe(dbgLogPre);
        }

        // Restore and persist the lines-to-fetch setting
        if (dbgLogLinesInput) {
            const _savedLines = localStorage.getItem("dbg_log_lines");
            if (_savedLines) {
                dbgLogLinesInput.value = _savedLines;
            }
            dbgLogLinesInput.addEventListener("change", function () {
                localStorage.setItem("dbg_log_lines", this.value);
            });
        }

        async function dbgRefreshLogList() {
            try {
                const resp = await fetch("/api/debug/logs");
                if (!resp.ok) return;
                const data = await resp.json();
                const currentVal = dbgLogFileSelect.val();
                dbgLogFileSelect.empty();
                $('<option value="" disabled selected>Select log file...</option>').appendTo(dbgLogFileSelect);
                data.files.forEach((file) => {
                    const opt = $(`<option value="${escapeHtml(file)}">${escapeHtml(file)}</option>`);
                    if (file === currentVal) opt.prop("selected", true);
                    dbgLogFileSelect.append(opt);
                });
            } catch (err) {
                console.error("Failed to list logs:", err);
            }
        }

        /**
         * Render filtered log lines into the DOM, applying level filter,
         * text search with <mark> highlighting, and updating the line counter.
         */
        function dbgApplyLogFilters() {
            const levelFilter = dbgLogLevelFilter ? dbgLogLevelFilter.value.trim().toUpperCase() : "";
            const searchTerm = dbgLogSearch ? dbgLogSearch.value.trim() : "";
            const searchLower = searchTerm.toLowerCase();

            let filtered = _rawLogLines;

            if (levelFilter) {
                filtered = filtered.filter((line) => line.toUpperCase().includes(levelFilter));
            }
            if (searchTerm) {
                filtered = filtered.filter((line) => line.toLowerCase().includes(searchLower));
            }

            dbgLogCount.textContent = `${filtered.length} / ${_rawLogLines.length} lines`;

            if (!searchTerm) {
                // No search — just escape and join
                dbgLogContent.innerHTML = filtered.map((l) => escapeHtml(l)).join("\n");
            } else {
                // Highlight search term with <mark>
                const escapedSearch = searchTerm.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
                const re = new RegExp(`(${escapedSearch})`, "gi");
                dbgLogContent.innerHTML = filtered.map((l) => escapeHtml(l).replace(re, "<mark>$1</mark>")).join("\n");
            }

            // Auto-scroll to bottom only when the user is already near the bottom,
            // so that manually scrolling up to read earlier lines is not interrupted.
            if (dbgLogPre) {
                const atBottom = dbgLogPre.scrollHeight - dbgLogPre.scrollTop - dbgLogPre.clientHeight < 40;
                if (atBottom) {
                    dbgLogPre.scrollTop = dbgLogPre.scrollHeight;
                }
            }
        }

        async function dbgLoadLogContent() {
            const filename = dbgLogFileSelect.val();
            if (!filename) return;
            try {
                const lines = dbgLogLinesInput ? parseInt(dbgLogLinesInput.value, 10) || 500 : 500;
                const resp = await fetch(`/api/debug/logs/${encodeURIComponent(filename)}?lines=${lines}`);
                if (resp.ok) {
                    const data = await resp.json();
                    _rawLogLines = data.content.split("\n");
                    dbgApplyLogFilters();
                } else {
                    const data = await resp.json().catch(() => ({}));
                    dbgLogContent.textContent = `Error loading log: ${httpErrorMessage(resp, data)}`;
                }
            } catch (err) {
                dbgLogContent.textContent = `Error loading log: ${err}`;
            }
        }

        dbgLogFileSelect.on("change", dbgLoadLogContent);
        document.getElementById("dbg-log-refresh-btn").addEventListener("click", dbgLoadLogContent);

        if (dbgLogLevelFilter) {
            dbgLogLevelFilter.addEventListener("change", dbgApplyLogFilters);
        }
        if (dbgLogSearch) {
            dbgLogSearch.addEventListener("input", dbgApplyLogFilters);
        }

        const dbgLogsTab = document.getElementById("dbg-logs-tab");
        if (dbgLogsTab) {
            dbgLogsTab.addEventListener("shown.bs.tab", dbgRefreshLogList);
        }

        if (dbgLogAutoRefresh) {
            dbgLogAutoRefresh.addEventListener("change", function () {
                if (this.checked) {
                    dbgLoadLogContent();
                    dbgLogRefreshInterval = setInterval(whenVisible(dbgLoadLogContent), 5000);
                } else {
                    if (dbgLogRefreshInterval) {
                        clearInterval(dbgLogRefreshInterval);
                        dbgLogRefreshInterval = null;
                    }
                }
            });
        }

        // Clean up intervals when leaving the Debug tab
        if (mainDebugTabBtn) {
            mainDebugTabBtn.addEventListener("hidden.bs.tab", function () {
                if (dbgStateInterval) {
                    clearInterval(dbgStateInterval);
                    dbgStateInterval = null;
                }
                if (dbgServicesInterval) {
                    clearInterval(dbgServicesInterval);
                    dbgServicesInterval = null;
                }
                if (dbgLogRefreshInterval) {
                    clearInterval(dbgLogRefreshInterval);
                    dbgLogRefreshInterval = null;
                    if (dbgLogAutoRefresh) dbgLogAutoRefresh.checked = false;
                }
            });
        }

        async function dbgRefreshBedLevel() {
            const statusEl = document.getElementById("dbg-bedlevel-status");
            const gridEl = document.getElementById("dbg-bedlevel-grid");
            const statsEl = document.getElementById("dbg-bedlevel-stats");
            const btn = document.getElementById("dbg-bedlevel-refresh");

            if (!statusEl || !gridEl) return;

            // Show loading state
            statusEl.innerHTML =
                '<div class="alert alert-info py-2 small mb-0">' +
                '<span class="spinner-border spinner-border-sm me-2" role="status"></span>' +
                "Sending M420 V — waiting for printer response (up to 15 s)...</div>";
            gridEl.style.display = "none";
            if (btn) btn.disabled = true;

            try {
                const resp = await fetch("/api/debug/bed-leveling");
                const data = await resp.json();

                if (!resp.ok) {
                    statusEl.innerHTML =
                        `<div class="alert alert-danger py-2 small mb-0">` +
                        `Error ${resp.status}: ${escapeHtml(data.error || "Unknown error")}</div>`;
                    return;
                }

                // Render stats bar
                if (statsEl) {
                    statsEl.innerHTML =
                        `<span><strong>Min:</strong> ${data.min.toFixed(3)} mm</span>` +
                        `<span><strong>Max:</strong> +${data.max.toFixed(3)} mm</span>` +
                        `<span><strong>Range:</strong> ${(data.max - data.min).toFixed(3)} mm</span>` +
                        `<span class="text-muted">(${data.rows}&times;${data.cols} grid)</span>`;
                }

                bedLevelRenderGrid(data.grid, data.min, data.max);

                statusEl.innerHTML = "";
                gridEl.style.display = "block";
            } catch (err) {
                statusEl.innerHTML =
                    `<div class="alert alert-danger py-2 small mb-0">` +
                    `Request failed: ${escapeHtml(String(err))}</div>`;
            } finally {
                if (btn) btn.disabled = false;
            }
        }

        // ------------------------------------------------------------------
        // Browser capabilities panel
        // ------------------------------------------------------------------
        (function () {
            const statusBadge = document.getElementById("dbg-clipboard-status");
            const statusDetail = document.getElementById("dbg-clipboard-detail");
            const resultEl = document.getElementById("dbg-clipboard-copy-result");

            if (!statusBadge) return;

            if (navigator.clipboard && navigator.clipboard.writeText) {
                statusBadge.className = "badge bg-success";
                statusBadge.textContent = "Available";
                statusDetail.textContent = "navigator.clipboard.writeText is supported";
            } else {
                statusBadge.className = "badge bg-warning text-dark";
                statusBadge.textContent = "Not available";
                statusDetail.textContent = "navigator.clipboard is undefined — copy buttons use execCommand fallback";
            }

            function showResult(ok, method) {
                if (!resultEl) return;
                resultEl.innerHTML = ok
                    ? `<span class="text-success">Copied via <strong>${escapeHtml(method)}</strong> — paste somewhere to verify.</span>`
                    : `<span class="text-danger">Copy failed via <strong>${escapeHtml(method)}</strong>.</span>`;
            }

            function execFallback(text) {
                const tmp = document.createElement("textarea");
                tmp.value = text;
                tmp.style.cssText = "position:fixed;opacity:0";
                document.body.appendChild(tmp);
                tmp.select();
                const ok = document.execCommand("copy");
                document.body.removeChild(tmp);
                return ok;
            }

            document.getElementById("dbg-clipboard-copy-native").addEventListener("click", function () {
                const text = document.getElementById("dbg-clipboard-test-input").value.trim();
                if (!text) return;
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    navigator.clipboard.writeText(text).then(
                        () => showResult(true, "navigator.clipboard"),
                        () => showResult(false, "navigator.clipboard"),
                    );
                } else {
                    const ok = execFallback(text);
                    showResult(ok, "execCommand (auto-fallback — clipboard API unavailable)");
                }
            });

            document.getElementById("dbg-clipboard-copy-fallback").addEventListener("click", function () {
                const text = document.getElementById("dbg-clipboard-test-input").value.trim();
                if (!text) return;
                const ok = execFallback(text);
                showResult(ok, "execCommand (forced fallback)");
            });

            const camResultEl = document.getElementById("dbg-cam-fake-result");
            const host = window.location.host;

            document.getElementById("dbg-cam-fake-printer-only")?.addEventListener("click", function () {
                const pi = getActivePrinterIndex();
                const base = "http://" + host;
                window._dbg.applyCameraSettings({
                    integration: {
                        enabled: true,
                        stream_url: base + "/api/camera/stream?printer_index=" + pi,
                        snapshot_url: base + "/api/snapshot?printer_index=" + pi,
                        api_key_required: false,
                    },
                });
                if (camResultEl)
                    camResultEl.innerHTML =
                        '<span class="text-success">Simulated printer-only (printer_index=' +
                        pi +
                        "). Check Setup \u2192 Camera for a single Stream URL.</span>";
            });

            document.getElementById("dbg-cam-fake-both")?.addEventListener("click", function () {
                const pi = getActivePrinterIndex();
                const base = "http://" + host;
                const q = "?printer_index=" + pi;
                window._dbg.applyCameraSettings({
                    integration: {
                        enabled: true,
                        stream_url: base + "/api/camera/stream" + q,
                        snapshot_url: base + "/api/snapshot" + q,
                        printer_stream_url: base + "/api/camera/stream" + q + "&source=printer",
                        external_stream_url: base + "/api/camera/stream" + q + "&source=external",
                        api_key_required: false,
                    },
                });
                if (camResultEl)
                    camResultEl.innerHTML =
                        '<span class="text-success">Simulated printer + external (printer_index=' +
                        pi +
                        "). Check Setup \u2192 Camera for both source URLs.</span>";
            });

            document.getElementById("dbg-cam-fake-clear")?.addEventListener("click", function () {
                window._dbg.applyCameraSettings({});
                if (camResultEl) camResultEl.textContent = "";
            });
        })();
    } // end debug tab block
}
