// Setup tab: account login, notifications, config backup, printer settings, camera,
// hotend, timelapse and MQTT settings.
import { apiFetch } from "../core/http.js";
import { getActivePrinterIndex, withActivePrinterQuery } from "../core/printer.js";
import { flash_message } from "../core/ui.js";
import { escapeHtml, httpErrorMessage } from "../core/util.js";
import {
    applyZOffsetState,
    loadZOffset,
    normalizeZOffsetMm,
    setPrinterVideoEnabled,
    setZOffsetControlsEnabled,
    setZOffsetStatus,
    videoEnabled,
    zOffsetRequest,
} from "./home.js";
import {
    _cameraState,
    _externalCameraPreviewEnabled,
    applyCameraRuntimeState,
    setExternalCameraPreviewFlag,
} from "./home-camera.js";

let _cameraSettingsLoading = false;

let appriseForm;

function titleCaseWords(text) {
    return String(text || "")
        .split("_")
        .filter(Boolean)
        .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
        .join(" ");
}

function renderPrinterSettingsSummary(data) {
    const statusEl = document.getElementById("printer-settings-summary-status");
    const highlightsEl = document.getElementById("printer-settings-highlights");
    const groupsEl = document.getElementById("printer-settings-groups");
    if (!statusEl || !highlightsEl || !groupsEl) {
        return;
    }

    const reportErrors = Object.values(data.reports || {})
        .filter((report) => report && report.available === false && report.error)
        .map((report) => report.label || report.name);

    const updated = new Date().toLocaleTimeString();
    statusEl.className = `mb-3 small ${reportErrors.length ? "text-warning" : "text-muted"}`;
    statusEl.textContent = reportErrors.length
        ? `Updated ${updated}. Partial data only: ${reportErrors.join(", ")}.`
        : `Updated ${updated}.`;

    const highlights = Array.isArray(data.highlights) ? data.highlights : [];
    if (!highlights.length) {
        highlightsEl.innerHTML = '<div class="text-muted small">No stable highlights available.</div>';
    } else {
        highlightsEl.innerHTML = highlights
            .map(
                (item) => `
                <div class="border rounded p-2">
                    <div class="text-muted small">${escapeHtml(item.label || item.command || "Value")}</div>
                    <div class="fw-semibold">${escapeHtml(item.value || "unknown")}</div>
                    <div class="small font-monospace text-body-secondary">${escapeHtml(item.command || "")}</div>
                </div>
            `,
            )
            .join("");
    }

    const groups = data.groups || {};
    const groupHtml = Object.entries(groups)
        .filter(([, entries]) => Array.isArray(entries) && entries.length)
        .map(
            ([name, entries]) => `
                <div>
                    <div class="text-muted small mb-1">${escapeHtml(titleCaseWords(name))}</div>
                    <div class="vstack gap-1">
                        ${entries
                            .map(
                                (entry) => `
                            <div class="border rounded px-2 py-1 font-monospace small">
                                <span class="text-body-secondary me-2">${escapeHtml(entry.command || "")}</span>
                                <span>${escapeHtml(entry.value || "")}</span>
                            </div>
                        `,
                            )
                            .join("")}
                    </div>
                </div>
            `,
        )
        .join("");

    groupsEl.innerHTML = groupHtml || '<div class="text-muted small">No grouped settings available.</div>';
}

async function loadPrinterSettingsSummary() {
    const statusEl = document.getElementById("printer-settings-summary-status");
    if (!statusEl) {
        return;
    }
    statusEl.className = "mb-3 text-muted small";
    statusEl.textContent = "Reading printer settings...";

    const { data, error } = await apiFetch(withActivePrinterQuery("/api/printer/settings-summary"));
    if (error) {
        throw new Error(error);
    }
    renderPrinterSettingsSummary(data);
}

async function nudgeZOffset(deltaMm) {
    setZOffsetStatus(`Nudging Z-offset by ${deltaMm > 0 ? "+" : ""}${deltaMm.toFixed(2)} mm...`, "info");
    const data = await zOffsetRequest("/api/printer/z-offset/nudge", { delta_mm: deltaMm });
    applyZOffsetState(data.confirmed || data.target || data.current, {
        populateTarget: true,
        statusMessage: data.message,
        statusCategory: "success",
    });
}

function applyCameraSettingsToForm(camera) {
    $("#camera-external-name").val(camera && camera.external ? camera.external.name || "" : "");
    $("#camera-external-stream-url").val(camera && camera.external ? camera.external.stream_url || "" : "");
    $("#camera-external-snapshot-url").val(camera && camera.external ? camera.external.snapshot_url || "" : "");

    const integration = camera && camera.integration ? camera.integration : {};
    $("#camera-integration-enabled").prop("checked", !!integration.enabled);
    $("#camera-integration-stream-url").val(integration.stream_url || "");
    $("#camera-integration-snapshot-url").val(integration.snapshot_url || "");

    const hasBothSources = !!(integration.printer_stream_url && integration.external_stream_url);
    $("#camera-source-urls-wrap").toggleClass("d-none", !hasBothSources);
    $("#camera-integration-printer-stream-url").val(hasBothSources ? integration.printer_stream_url : "");
    $("#camera-integration-external-stream-url").val(hasBothSources ? integration.external_stream_url : "");

    const statusEl = $("#camera-integration-status");
    if (statusEl.length) {
        let statusText = integration.enabled
            ? "Integration endpoint is enabled for this printer."
            : "Integration endpoint is disabled for this printer.";
        if (integration.ffmpeg_available === false) {
            statusText += " Install ffmpeg to use the stream.";
        }
        if (integration.api_key_required) {
            statusText += " API-key auth is active — replace YOUR_API_KEY in the URLs above with your key.";
        }
        statusEl.text(statusText);
    }
}

async function loadCameraSettings() {
    if (_cameraSettingsLoading) {
        return;
    }
    _cameraSettingsLoading = true;
    try {
        const { data, error } = await apiFetch(withActivePrinterQuery("/api/settings/camera"));
        if (error) {
            throw new Error(error);
        }
        applyCameraRuntimeState(data.camera || {});
        applyCameraSettingsToForm(data.camera || {});
    } catch (err) {
        flash_message(`Failed to load camera settings: ${err.message || err}`, "danger");
    } finally {
        _cameraSettingsLoading = false;
    }
}

async function saveCameraSettings(payload, successMessage = null) {
    const { data, error } = await apiFetch(withActivePrinterQuery("/api/settings/camera"), {
        method: "POST",
        json: { camera: payload },
    });
    if (error) {
        throw new Error(error);
    }
    applyCameraRuntimeState(data.camera || {});
    applyCameraSettingsToForm(data.camera || {});
    if (_cameraState.effectiveSource !== "printer" && videoEnabled) {
        setPrinterVideoEnabled(false);
    }
    if (successMessage) {
        flash_message(successMessage, "success");
    }
    return data.camera || {};
}

function copyIntegrationUrl(inputId, label) {
    const url = $("#" + inputId)
        .val()
        .trim();
    if (!url) {
        flash_message("No URL to copy. Enable the integration stream and save first.", "warning");
        return;
    }
    const fallback = () => {
        const el = document.getElementById(inputId);
        if (el) {
            el.select();
            document.execCommand("copy");
        }
        flash_message("URL selected — press Ctrl+C to copy.", "info");
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard
            .writeText(url)
            .then(() => flash_message(`${label} copied to clipboard.`, "success"), fallback);
    } else {
        fallback();
    }
}

/**
 * Hotend setting (Setup -> Printer): all-metal hotend raises the nozzle limit to 300°C.
 * Stored per-printer in the filament-service settings, but managed independently here.
 */
function setHotendStatus(message, kind = "muted") {
    const statusEl = document.getElementById("printer-hotend-status");
    if (!statusEl) {
        return;
    }
    statusEl.textContent = message;
    statusEl.className = `text-${kind} small mt-2`;
}

// Keep the Home tab's nozzle input limit in step with the server's ceiling for the
// active printer (M5C or All-Metal Hotend: 300 C, otherwise 260 C).
function applyNozzleMaxTemp(filamentService) {
    const max = parseInt((filamentService || {}).nozzle_max_temp, 10);
    if (max > 0) {
        $("#set-nozzle-temp").attr("max", max);
    }
}

async function loadHotendSettings() {
    const checkboxEl = document.getElementById("printer-all-metal-hotend");
    if (!checkboxEl) {
        return;
    }
    try {
        const { data, error } = await apiFetch(withActivePrinterQuery("/api/settings/filament-service"));
        if (error) {
            throw new Error(error);
        }
        checkboxEl.checked = !!(data.filament_service || {}).all_metal_hotend;
        applyNozzleMaxTemp(data.filament_service);
    } catch (err) {
        setHotendStatus(`Failed to load hotend setting: ${err.message || err}`, "danger");
    }
}

let timelapseForm;

let mqttForm;

/**
 * The Printer MQTT Broker card (T-08.3-01): which broker ankerctl uses and whether the printer
 * talks to it, from /api/health/details (`mqtt_broker`, and the printer's `online` and
 * `last_message_age_sec`). Returns plain text for the three rows; the caller sets textContent.
 */
export function describeMqttBroker(report, printerIndex) {
    const broker = (report && report.mqtt_broker) || {};
    const printers = (report && report.printers) || {};
    const printer = printers[String(printerIndex)] || null;
    let name;
    if (broker.mode === "local") {
        const where = broker.host ? `${broker.host}:${broker.port}` : "not set";
        name = `Local broker (${where})`;
        if (broker.ca_cert) {
            name += `, CA ${broker.ca_cert}`;
        }
    } else if (broker.mode === "cloud") {
        name = "Anker cloud (by the account's region)";
    } else {
        name = "Unknown";
    }
    let client;
    if (broker.error) {
        client = `Not connected: ${broker.error}`;
    } else if (printer && printer.mqtt) {
        client = printer.mqtt === "Running" ? "Connected" : `Not connected (${printer.mqtt})`;
    } else {
        client = "No MQTT service for this printer";
    }
    let printerText;
    if (!printer) {
        printerText = "Unknown";
    } else if (printer.last_message_age_sec === null || printer.last_message_age_sec === undefined) {
        printerText = "No message from the printer yet";
    } else {
        const age = Math.round(printer.last_message_age_sec);
        printerText = printer.online
            ? `Connected (last message ${age} s ago)`
            : `Not connected (last message ${age} s ago)`;
    }
    return { name, client, printer: printerText, ok: Boolean(printer && printer.online && !broker.error) };
}

async function loadMqttBrokerStatus() {
    const nameEl = document.getElementById("mqtt-broker-name");
    const clientEl = document.getElementById("mqtt-broker-client");
    const printerEl = document.getElementById("mqtt-broker-printer");
    if (!nameEl || !clientEl || !printerEl) {
        return;
    }
    const { data, error } = await apiFetch("/api/health/details");
    if (!data || !data.mqtt_broker) {
        nameEl.textContent = `Unavailable: ${error || "no answer"}`;
        return;
    }
    const text = describeMqttBroker(data, getActivePrinterIndex());
    nameEl.textContent = text.name;
    clientEl.textContent = text.client;
    printerEl.textContent = text.printer;
    printerEl.className = `col-sm-8 ${text.ok ? "text-success" : "text-warning"}`;
}

export function init() {
    appriseForm = $("#apprise-form");
    if (appriseForm.length) {
        const appriseFields = {
            enabled: $("#apprise-enabled"),
            serverUrl: $("#apprise-server-url"),
            key: $("#apprise-key"),
            tag: $("#apprise-tag"),
            progressInterval: $("#apprise-progress-interval"),
            snapshotQuality: $("#apprise-snapshot-quality"),
            snapshotFallback: $("#apprise-snapshot-fallback"),
            snapshotLight: $("#apprise-snapshot-light"),
            progressIncludeImage: $("#apprise-progress-image"),
            events: {
                print_started: $("#apprise-event-print-started"),
                print_finished: $("#apprise-event-print-finished"),
                print_failed: $("#apprise-event-print-failed"),
                gcode_uploaded: $("#apprise-event-gcode-uploaded"),
                print_progress: $("#apprise-event-print-progress"),
            },
        };
        const appriseButtons = {
            save: $("#apprise-save"),
            test: $("#apprise-test"),
        };

        const setAppriseBusy = (busy) => {
            appriseButtons.save.prop("disabled", busy);
            appriseButtons.test.prop("disabled", busy);
        };

        const buildAppriseConfig = () => {
            const interval = parseInt(appriseFields.progressInterval.val(), 10);
            const snapshotQuality = appriseFields.snapshotQuality.val().trim().toLowerCase();
            return {
                enabled: appriseFields.enabled.is(":checked"),
                server_url: appriseFields.serverUrl.val().trim(),
                key: appriseFields.key.val().trim(),
                tag: appriseFields.tag.val().trim(),
                events: {
                    print_started: appriseFields.events.print_started.is(":checked"),
                    print_finished: appriseFields.events.print_finished.is(":checked"),
                    print_failed: appriseFields.events.print_failed.is(":checked"),
                    gcode_uploaded: appriseFields.events.gcode_uploaded.is(":checked"),
                    print_progress: appriseFields.events.print_progress.is(":checked"),
                },
                progress: {
                    interval_percent: Number.isNaN(interval) ? 25 : interval,
                    include_image: appriseFields.progressIncludeImage.is(":checked"),
                    snapshot_quality: snapshotQuality || "hd",
                    snapshot_fallback: appriseFields.snapshotFallback.is(":checked"),
                    snapshot_light: appriseFields.snapshotLight.is(":checked"),
                },
            };
        };

        const applyAppriseSettings = (apprise) => {
            const settings = apprise || {};
            const events = settings.events || {};
            const progress = settings.progress || {};
            appriseFields.enabled.prop("checked", Boolean(settings.enabled));
            appriseFields.serverUrl.val(settings.server_url || "");
            appriseFields.key.val(settings.key || "");
            appriseFields.tag.val(settings.tag || "");
            appriseFields.events.print_started.prop("checked", Boolean(events.print_started));
            appriseFields.events.print_finished.prop("checked", Boolean(events.print_finished));
            appriseFields.events.print_failed.prop("checked", Boolean(events.print_failed));
            appriseFields.events.gcode_uploaded.prop("checked", Boolean(events.gcode_uploaded));
            appriseFields.events.print_progress.prop("checked", Boolean(events.print_progress));
            if (progress.interval_percent !== undefined && progress.interval_percent !== null) {
                appriseFields.progressInterval.val(progress.interval_percent);
            } else {
                appriseFields.progressInterval.val("");
            }
            appriseFields.progressIncludeImage.prop("checked", Boolean(progress.include_image));
            appriseFields.snapshotQuality.val(progress.snapshot_quality || "hd");
            appriseFields.snapshotFallback.prop("checked", progress.snapshot_fallback !== false);
            appriseFields.snapshotLight.prop("checked", Boolean(progress.snapshot_light));
        };

        const loadAppriseSettings = async () => {
            setAppriseBusy(true);
            try {
                const { data, error } = await apiFetch("/api/notifications/settings", { strict: true });
                if (!error) {
                    applyAppriseSettings(data.apprise || {});
                } else {
                    flash_message(`Failed to load notifications: ${error}`, "danger");
                }
            } catch (err) {
                flash_message(`Failed to load notifications: ${err}`, "danger");
            } finally {
                setAppriseBusy(false);
            }
        };

        appriseButtons.save.on("click", async function () {
            setAppriseBusy(true);
            const payload = { apprise: buildAppriseConfig() };
            try {
                const { data, error } = await apiFetch("/api/notifications/settings", {
                    method: "POST",
                    json: payload,
                });
                if (!error) {
                    if (data.apprise) {
                        applyAppriseSettings(data.apprise);
                    }
                    flash_message("Notification settings saved", "success");
                } else {
                    flash_message(`Failed to save notifications: ${error}`, "danger");
                }
            } catch (err) {
                flash_message(`Failed to save notifications: ${err}`, "danger");
            } finally {
                setAppriseBusy(false);
            }
        });

        appriseButtons.test.on("click", async function () {
            setAppriseBusy(true);
            const payload = { apprise: buildAppriseConfig() };
            try {
                const { data, error } = await apiFetch("/api/notifications/test", {
                    method: "POST",
                    json: payload,
                });
                if (!error) {
                    flash_message(data.message || "Test notification sent", "success");
                } else {
                    flash_message(`Test notification failed: ${error}`, "danger");
                }
            } catch (err) {
                flash_message(`Test notification failed: ${err}`, "danger");
            } finally {
                setAppriseBusy(false);
            }
        });

        loadAppriseSettings();
    }

    (function (selectElement) {
        if (!selectElement.length) return;
        const countryCodes = selectElement.data("countrycodes");
        const currentCountry = selectElement.data("country");
        countryCodes.forEach((item) => {
            const opt = document.createElement("option");
            opt.value = item.c;
            opt.textContent = item.n;
            opt.selected = currentCountry == item.c;
            selectElement[0].appendChild(opt);
        });
    })($("#loginCountry"));

    $("#captchaRow").hide();
    $("#loginCaptchaId").val("");

    $("#config-login-form").on("submit", function (e) {
        e.preventDefault();

        (async () => {
            const form = $("#config-login-form");
            const url = form.attr("action");
            const submitBtn = $("#login");
            const originalButtonHtml = submitBtn.html();

            const form_data = new URLSearchParams();
            for (const pair of new FormData(form.get(0))) {
                form_data.append(pair[0], pair[1]);
            }

            submitBtn.prop("disabled", true);
            submitBtn.html(
                '<span class="spinner-border spinner-border-sm me-2" role="status" aria-hidden="true"></span>Working...',
            );

            try {
                const { resp, data, error } = await apiFetch(url, {
                    method: "POST",
                    body: form_data,
                    strict: true,
                });

                if (resp.status < 300) {
                    const input = $("#loginCaptchaText");
                    if ("redirect" in data) {
                        document.location = data["redirect"];
                        return;
                    } else if ("error" in data) {
                        flash_message(data["error"], "danger");
                        input.get(0).focus();
                    } else if ("captcha_id" in data) {
                        input.val("");
                        input.attr("aria-required", "true");
                        input.prop("required", true);
                        input.get(0).focus();
                        $("#loginCaptchaId").val(data["captcha_id"]);
                        $("#loginCaptchaImg").attr("src", data["captcha_url"]);
                        $("#captchaRow").show();
                    }
                } else {
                    flash_message(`Login failed: ${error}`, "danger");
                }
            } finally {
                submitBtn.prop("disabled", false);
                submitBtn.html(originalButtonHtml);
            }
        })();
    });

    $("#upload-rate").on("change", function () {
        const rate = $(this).val();
        const form_data = new URLSearchParams();
        form_data.append("upload_rate_mbps", rate);

        (async () => {
            const { data, error } = await apiFetch("/api/ankerctl/config/upload-rate", {
                method: "POST",
                body: form_data,
            });
            if (!error) {
                const effectiveRate = data.effective_upload_rate_mbps ?? rate;
                const effectiveSource = data.effective_upload_rate_source || "config";
                if (effectiveSource === "config") {
                    flash_message(`Upload rate set to ${effectiveRate} Mbps`, "success");
                } else {
                    flash_message(
                        `Saved ${rate} Mbps, but effective upload rate is ${effectiveRate} Mbps from ${effectiveSource}`,
                        "warning",
                    );
                }
            } else {
                flash_message(`Failed to update upload rate: ${error}`, "danger");
            }
        })();
    });

    // Backup export: the response is the encrypted archive, saved through a temporary link.
    $("#config-export-form").on("submit", function (e) {
        e.preventDefault();
        (async () => {
            const form = $("#config-export-form");
            const btn = $("#exportConfig");
            btn.prop("disabled", true);
            try {
                const { resp, data, error } = await apiFetch(form.attr("action"), {
                    method: "POST",
                    body: new URLSearchParams(new FormData(form.get(0))),
                    parse: "blob",
                });
                if (error) {
                    flash_message(`Export failed: ${error}`, "danger");
                    return;
                }
                const disposition = resp.headers.get("Content-Disposition") || "";
                const match = /filename="([^"]+)"/.exec(disposition);
                const url = URL.createObjectURL(data);
                const link = document.createElement("a");
                link.href = url;
                link.download = match ? match[1] : "ankerctl-backup.ankerctl";
                document.body.appendChild(link);
                link.click();
                link.remove();
                setTimeout(() => URL.revokeObjectURL(url), 10000);
                $("#exportPassphrase").val("");
                flash_message("Backup downloaded. Store it, and its passphrase, away from this machine.", "success");
            } catch (err) {
                flash_message(`Export failed: ${err}`, "danger");
            } finally {
                btn.prop("disabled", false);
            }
        })();
    });

    $("#config-import-form").on("submit", function (e) {
        e.preventDefault();
        (async () => {
            const form = $("#config-import-form");
            const btn = $("#importBackup");
            btn.prop("disabled", true);
            try {
                const { resp, data } = await apiFetch(form.attr("action"), {
                    method: "POST",
                    body: new FormData(form.get(0)),
                });
                if (resp.ok && data.redirect) {
                    document.location = data.redirect;
                    return;
                }
                if (resp.status === 409 && data.confirm_required) {
                    flash_message(
                        "A configuration already exists. Tick \"Replace the current configuration\" to restore over it.",
                        "warning",
                    );
                    return;
                }
                flash_message(`Restore failed: ${httpErrorMessage(resp, data)}`, "danger");
            } catch (err) {
                flash_message(`Restore failed: ${err}`, "danger");
            } finally {
                btn.prop("disabled", false);
            }
        })();
    });

    $("#config-manual-form").on("submit", function (e) {
        e.preventDefault();
        (async () => {
            const form = $("#config-manual-form");
            const btn = $("#manualSave");
            btn.prop("disabled", true);
            try {
                const { resp, data } = await apiFetch(form.attr("action"), {
                    method: "POST",
                    body: new URLSearchParams(new FormData(form.get(0))),
                });
                if (resp.ok && data.redirect) {
                    document.location = data.redirect;
                    return;
                }
                if (resp.status === 409 && data.confirm_required) {
                    flash_message(
                        "A configuration already exists. Tick \"Replace the current configuration\" to save over it.",
                        "warning",
                    );
                    return;
                }
                flash_message(`Manual configuration failed: ${httpErrorMessage(resp, data)}`, "danger");
            } catch (err) {
                flash_message(`Manual configuration failed: ${err}`, "danger");
            } finally {
                btn.prop("disabled", false);
            }
        })();
    });

    $("#printer-ip-form").on("submit", async function (event) {
        event.preventDefault();
        const btn = $("#printer-ip-save-btn");
        const ipAddr = String($("#printer-ip-input").val() || "").trim();
        if (!ipAddr) {
            flash_message("Enter the printer's IPv4 address.", "warning");
            return;
        }
        btn.prop("disabled", true);

        try {
            const { data, error } = await apiFetch("/api/printers/ip", { method: "POST", json: { ip_addr: ipAddr } });
            if (error) {
                flash_message(`Saving the printer IP failed: ${error}`, "danger");
                return;
            }

            const active = data.active_printer || {};
            const savedIp = active.ip_addr || ipAddr;
            $("#printer-ip-display").text(savedIp);
            $("#printer-ip-input").val("");
            flash_message(
                `Saved ${savedIp} for ${active.name || "the active printer"}. Reload services to reconnect.`,
                "success",
            );
        } catch (err) {
            flash_message(`Saving the printer IP failed: ${err}`, "danger");
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#printer-lan-search-btn").on("click", async function () {
        const btn = $(this);
        const status = $("#printer-lan-search-result");
        btn.prop("disabled", true);
        status.text("Searching...");

        try {
            const { data, error } = await apiFetch("/api/printers/lan-search", { method: "POST" });
            if (error) {
                status.text("");
                flash_message(`LAN search failed: ${error}`, "danger");
                return;
            }

            const active = data.active_printer || {};
            const savedIp = active.ip_addr || "not set";
            $("#printer-ip-display").text(savedIp);

            const discovered = Array.isArray(data.discovered) ? data.discovered : [];
            const summary = discovered
                .map((item) => `${item.duid} -> ${item.ip_addr}${item.persisted ? " (saved)" : ""}`)
                .join(", ");
            status.text(summary || "No matching printers saved.");

            if (active.updated) {
                flash_message(
                    `LAN search updated ${active.name || "the active printer"} to ${savedIp}. Reload services to reconnect.`,
                    "success",
                );
            } else if (data.saved_count > 0) {
                flash_message(
                    `LAN search saved ${data.saved_count} printer IP entr${data.saved_count === 1 ? "y" : "ies"} to default.json.`,
                    "success",
                );
            } else {
                flash_message("LAN search found printers, but none matched the configured DUIDs.", "warning");
            }
        } catch (err) {
            status.text("");
            flash_message(`LAN search failed: ${err}`, "danger");
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#printer-settings-refresh-btn").on("click", async function () {
        const btn = $(this);
        btn.prop("disabled", true);
        try {
            await loadPrinterSettingsSummary();
        } catch (err) {
            const statusEl = document.getElementById("printer-settings-summary-status");
            if (statusEl) {
                statusEl.className = "mb-3 text-danger small";
                statusEl.textContent = `Refresh failed: ${err.message}`;
            }
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#mqtt-broker-refresh-btn").on("click", function () {
        loadMqttBrokerStatus().catch((err) => console.warn("Failed to read the MQTT broker status", err));
    });
    $("#setup-printer-tab").on("shown.bs.tab", function () {
        loadMqttBrokerStatus().catch((err) => console.warn("Failed to read the MQTT broker status", err));
    });
    loadMqttBrokerStatus().catch((err) => console.warn("Failed to read the MQTT broker status", err));

    if (document.getElementById("printer-settings-summary-status")) {
        loadPrinterSettingsSummary().catch(function (err) {
            const statusEl = document.getElementById("printer-settings-summary-status");
            if (statusEl) {
                statusEl.className = "mb-3 text-warning small";
                statusEl.textContent = `Initial read failed: ${err.message}`;
            }
        });
    }

    $("#z-offset-refresh-btn").on("click", async function () {
        const btn = $(this);
        btn.prop("disabled", true);
        setZOffsetControlsEnabled(false);
        setZOffsetStatus("Reading live Z-offset from MQTT 1021...", "info");
        try {
            const data = await loadZOffset(true, {
                populateTarget: true,
                statusMessage: true,
                statusCategory: "success",
            });
            applyZOffsetState(data.z_offset, { populateTarget: true });
        } catch (err) {
            setZOffsetStatus(`Refresh failed: ${err.message}`, "danger");
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#z-offset-set-btn").on("click", async function () {
        const btn = $(this);
        const targetRaw = $("#z-offset-target").val();
        const targetMm = normalizeZOffsetMm(targetRaw);
        if (targetMm === null) {
            setZOffsetStatus("Target Z-offset must be a valid number.", "warning");
            return;
        }

        btn.prop("disabled", true);
        setZOffsetStatus(`Setting Z-offset to ${targetMm.toFixed(2)} mm...`, "info");
        try {
            const data = await zOffsetRequest("/api/printer/z-offset", { target_mm: targetMm });
            applyZOffsetState(data.confirmed || data.target || data.current, {
                populateTarget: true,
                statusMessage: data.message,
                statusCategory: data.changed === false ? "secondary" : "success",
            });
        } catch (err) {
            setZOffsetStatus(`Set failed: ${err.message}`, "danger");
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#z-offset-minus-btn").on("click", async function () {
        const btn = $(this);
        btn.prop("disabled", true);
        try {
            await nudgeZOffset(-0.01);
        } catch (err) {
            setZOffsetStatus(`Nudge failed: ${err.message}`, "danger");
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#z-offset-plus-btn").on("click", async function () {
        const btn = $(this);
        btn.prop("disabled", true);
        try {
            await nudgeZOffset(0.01);
        } catch (err) {
            setZOffsetStatus(`Nudge failed: ${err.message}`, "danger");
        } finally {
            btn.prop("disabled", false);
        }
    });

    setZOffsetControlsEnabled(false);
    setZOffsetStatus("Reading live Z-offset from MQTT 1021...", "info");
    loadZOffset(true, {
        populateTarget: true,
        statusMessage: true,
        statusCategory: "secondary",
    }).catch(function (err) {
        setZOffsetControlsEnabled(false);
        setZOffsetStatus(`Initial read failed: ${err.message}`, "warning");
    });

    window._dbg = window._dbg || {};
    window._dbg.applyCameraSettings = applyCameraSettingsToForm;

    $("#camera-save").on("click", async function () {
        const btn = $(this);
        btn.prop("disabled", true);
        try {
            await saveCameraSettings(
                {
                    external: {
                        name: $("#camera-external-name").val().trim(),
                        stream_url: $("#camera-external-stream-url").val().trim(),
                        snapshot_url: $("#camera-external-snapshot-url").val().trim(),
                    },
                },
                "External camera settings saved",
            );
        } catch (err) {
            flash_message(`Failed to save camera settings: ${err.message || err}`, "danger");
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#camera-integration-save").on("click", async function () {
        const btn = $(this);
        btn.prop("disabled", true);
        try {
            await saveCameraSettings(
                {
                    integration: {
                        enabled: !!$("#camera-integration-enabled").prop("checked"),
                    },
                },
                "Integration stream settings saved",
            );
        } catch (err) {
            flash_message(`Failed to save integration stream settings: ${err.message || err}`, "danger");
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#camera-integration-copy-stream").on("click", function () {
        copyIntegrationUrl("camera-integration-stream-url", "Stream URL");
    });

    $("#camera-integration-copy-snapshot").on("click", function () {
        copyIntegrationUrl("camera-integration-snapshot-url", "Snapshot URL");
    });

    $("#camera-integration-copy-printer-stream").on("click", function () {
        copyIntegrationUrl("camera-integration-printer-stream-url", "Printer Stream URL");
    });

    $("#camera-integration-copy-external-stream").on("click", function () {
        copyIntegrationUrl("camera-integration-external-stream-url", "External Stream URL");
    });

    $("#camera-source-select").on("change", async function () {
        const select = $(this);
        const selected = select.val() || "printer";
        const previousExternalPreviewEnabled = _externalCameraPreviewEnabled;
        const previousPrinterVideoEnabled = videoEnabled;
        select.prop("disabled", true);
        try {
            if (selected === "external") {
                setExternalCameraPreviewFlag(false);
                _cameraState.previewError = null;
            } else {
                setPrinterVideoEnabled(false);
            }
            const successMessage =
                selected === "external"
                    ? _cameraState.externalConfigured
                        ? "Camera source switched to external camera."
                        : "External camera selected. Finish setup in Setup -> Camera to use it."
                    : "Camera source switched to printer camera.";
            await saveCameraSettings({ source: selected }, successMessage);
        } catch (err) {
            setExternalCameraPreviewFlag(previousExternalPreviewEnabled);
            if (previousPrinterVideoEnabled !== videoEnabled) {
                setPrinterVideoEnabled(previousPrinterVideoEnabled);
            }
            flash_message(`Failed to switch camera source: ${err.message || err}`, "danger");
            await loadCameraSettings();
        } finally {
            select.prop("disabled", false);
        }
    });

    $("#launcher-download-btn").on("click", async function () {
        const btn = $(this);
        const installDir = ($("#launcher-install-dir").val() || "").trim();
        if (!installDir) {
            flash_message("Enter the Ankerctl folder before downloading the launcher.", "warning");
            return;
        }
        btn.prop("disabled", true);
        try {
            // A failure may be JSON or plain text: the body is read below.
            const { resp } = await apiFetch("/api/settings/launcher-bat", {
                method: "POST",
                json: { install_dir: installDir },
                parse: "none",
            });
            const data = await resp.blob();
            if (!resp.ok) {
                const text = await data.text().catch(() => "");
                let errorMessage = `HTTP ${resp.status}`;
                try {
                    const parsed = JSON.parse(text);
                    errorMessage = parsed.error || errorMessage;
                } catch (_err) {
                    if (text) {
                        errorMessage = text;
                    }
                }
                throw new Error(errorMessage);
            }

            const url = URL.createObjectURL(data);
            const link = document.createElement("a");
            link.href = url;
            link.download = "ankerctl-launcher.bat";
            document.body.appendChild(link);
            link.click();
            link.remove();
            URL.revokeObjectURL(url);
            flash_message("Windows launcher downloaded.", "success");
        } catch (err) {
            flash_message(`Failed to download launcher: ${err.message || err}`, "danger");
        } finally {
            btn.prop("disabled", false);
        }
    });

    loadCameraSettings();

    $("#printer-save-hotend-btn").on("click", async function () {
        const btn = $(this);
        const checkboxEl = document.getElementById("printer-all-metal-hotend");
        btn.prop("disabled", true);
        try {
            const { data, error } = await apiFetch(withActivePrinterQuery("/api/settings/filament-service"), {
                method: "POST",
                json: {
                    filament_service: { all_metal_hotend: !!checkboxEl?.checked },
                },
            });
            if (error) {
                throw new Error(error);
            }
            if (checkboxEl) {
                checkboxEl.checked = !!(data.filament_service || {}).all_metal_hotend;
            }
            applyNozzleMaxTemp(data.filament_service);
            setHotendStatus("Hotend setting saved.", "success");
        } catch (err) {
            setHotendStatus(`Failed to save hotend setting: ${err.message || err}`, "danger");
        } finally {
            btn.prop("disabled", false);
        }
    });

    // Reload the per-printer hotend setting when the active printer changes (navbar switch).
    document.addEventListener("printerChanged", function () {
        loadHotendSettings();
    });

    loadHotendSettings();

    /**
     * Timelapse Settings
     */
    timelapseForm = $("#timelapse-form");
    if (timelapseForm.length) {
        const tlFields = {
            enabled: $("#timelapse-enabled"),
            interval: $("#timelapse-interval"),
            maxVideos: $("#timelapse-max-videos"),
            persistent: $("#timelapse-persistent"),
            cameraSource: $("#timelapse-camera-source"),
            light: $("#timelapse-light"),
        };
        const tlSaveBtn = $("#timelapse-save");

        const loadTimelapseSettings = async () => {
            try {
                const { resp, data } = await apiFetch(withActivePrinterQuery("/api/settings/timelapse"), {
                    strict: true,
                });
                if (resp.ok) {
                    const cfg = data.timelapse || {};
                    tlFields.enabled.prop("checked", Boolean(cfg.enabled));
                    tlFields.interval.val(cfg.interval || 30);
                    tlFields.maxVideos.val(cfg.max_videos || 10);
                    tlFields.persistent.prop("checked", cfg.save_persistent !== false);
                    tlFields.cameraSource.val(cfg.camera_source || "follow");
                    tlFields.light.val(cfg.light || "");
                }
            } catch (err) {
                console.error("Failed to load timelapse settings:", err);
            }
        };

        tlSaveBtn.on("click", async function () {
            const btn = $(this);
            btn.prop("disabled", true);
            const payload = {
                timelapse: {
                    enabled: tlFields.enabled.is(":checked"),
                    interval: parseInt(tlFields.interval.val(), 10) || 30,
                    max_videos: parseInt(tlFields.maxVideos.val(), 10) || 10,
                    save_persistent: tlFields.persistent.is(":checked"),
                    camera_source: tlFields.cameraSource.val() || "follow",
                    light: tlFields.light.val() || null,
                },
            };
            try {
                const { error } = await apiFetch(withActivePrinterQuery("/api/settings/timelapse"), {
                    method: "POST",
                    json: payload,
                });
                if (!error) {
                    flash_message("Timelapse settings saved", "success");
                    loadTimelapseSettings(); // Reload to confirm
                } else {
                    flash_message(`Failed to save: ${error}`, "danger");
                }
            } catch (err) {
                flash_message(`Error: ${err.message}`, "danger");
            } finally {
                btn.prop("disabled", false);
            }
        });

        // Load on tab show or init
        loadTimelapseSettings();
    }

    /**
     * MQTT Settings
     */
    mqttForm = $("#mqtt-form");
    if (mqttForm.length) {
        const mqttFields = {
            enabled: $("#mqtt-enabled"),
            host: $("#mqtt-host"),
            port: $("#mqtt-port"),
            user: $("#mqtt-user"),
            password: $("#mqtt-password"),
            prefix: $("#mqtt-prefix"),
            haApiBaseUrl: $("#ha-api-base-url"),
            haApiToken: $("#ha-api-token"),
        };
        const mqttSaveBtn = $("#mqtt-save");

        const loadMqttSettings = async () => {
            try {
                const { resp, data } = await apiFetch("/api/settings/mqtt", { strict: true });
                if (resp.ok) {
                    const cfg = data.home_assistant || {};
                    mqttFields.enabled.prop("checked", Boolean(cfg.enabled));
                    mqttFields.host.val(cfg.mqtt_host || "");
                    mqttFields.port.val(cfg.mqtt_port || 1883);
                    mqttFields.user.val(cfg.mqtt_username || "");
                    mqttFields.password.val(cfg.mqtt_password || "");
                    mqttFields.prefix.val(cfg.discovery_prefix || "homeassistant");
                    mqttFields.haApiBaseUrl.val(cfg.ha_base_url || "");
                    mqttFields.haApiToken.val(cfg.ha_token || "");
                }
            } catch (err) {
                console.error("Failed to load MQTT settings:", err);
            }
        };

        mqttSaveBtn.on("click", async function () {
            const btn = $(this);
            btn.prop("disabled", true);
            const payload = {
                home_assistant: {
                    enabled: mqttFields.enabled.is(":checked"),
                    mqtt_host: mqttFields.host.val().trim(),
                    mqtt_port: parseInt(mqttFields.port.val(), 10) || 1883,
                    mqtt_username: mqttFields.user.val().trim(),
                    mqtt_password: mqttFields.password.val().trim(),
                    discovery_prefix: mqttFields.prefix.val().trim(),
                    ha_base_url: mqttFields.haApiBaseUrl.val().trim(),
                    ha_token: mqttFields.haApiToken.val().trim(),
                },
            };
            try {
                const { error } = await apiFetch("/api/settings/mqtt", {
                    method: "POST",
                    json: payload,
                });
                if (!error) {
                    flash_message("MQTT settings saved. Service restarting...", "success");
                    setTimeout(loadMqttSettings, 1000);
                } else {
                    flash_message(`Failed to save: ${error}`, "danger");
                }
            } catch (err) {
                flash_message(`Error: ${err.message}`, "danger");
            } finally {
                btn.prop("disabled", false);
            }
        });

        loadMqttSettings();
    }
}
