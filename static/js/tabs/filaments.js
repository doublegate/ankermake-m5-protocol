// Filaments tab: filament profiles, the filament service and filament swap.
import { apiFetch } from "../core/http.js";
import { withActivePrinterQuery } from "../core/printer.js";
import { flash_message } from "../core/ui.js";
import { escapeHtml, formatServiceTempValue } from "../core/util.js";
import { sendPrinterGCode } from "./home.js";

let filamentModal;
let bsFilamentModal;

function filamentToggleScarf() {
    const enabled = document.getElementById("filament-scarf-enabled");
    const opts = document.getElementById("filament-scarf-opts");
    if (enabled && opts) opts.style.display = enabled.checked ? "" : "none";
}

function filamentToggleWipe() {
    const enabled = document.getElementById("filament-wipe-enabled");
    const opts = document.getElementById("filament-wipe-opts");
    if (enabled && opts) opts.style.display = enabled.checked ? "" : "none";
}

function filamentReadForm() {
    return {
        name: document.getElementById("filament-name").value.trim(),
        brand: document.getElementById("filament-brand").value.trim(),
        material: document.getElementById("filament-material").value.trim(),
        color: document.getElementById("filament-color").value,
        nozzle_temp_other_layer: parseInt(document.getElementById("filament-nozzle-temp-other").value, 10) || 0,
        nozzle_temp_first_layer: parseInt(document.getElementById("filament-nozzle-temp-first").value, 10) || 0,
        bed_temp_other_layer: parseInt(document.getElementById("filament-bed-temp-other").value, 10) || 0,
        bed_temp_first_layer: parseInt(document.getElementById("filament-bed-temp-first").value, 10) || 0,
        flow_rate: parseFloat(document.getElementById("filament-flow-rate").value) || 1.0,
        filament_diameter: parseFloat(document.getElementById("filament-diameter").value) || 1.75,
        pressure_advance: parseFloat(document.getElementById("filament-pressure-advance").value) || 0,
        max_volumetric_speed: parseFloat(document.getElementById("filament-max-vol-speed").value) || 0,
        travel_speed: parseInt(document.getElementById("filament-travel-speed").value, 10) || 0,
        perimeter_speed: parseInt(document.getElementById("filament-perimeter-speed").value, 10) || 0,
        infill_speed: parseInt(document.getElementById("filament-infill-speed").value, 10) || 0,
        cooling_enabled: document.getElementById("filament-cooling-enabled").checked ? 1 : 0,
        cooling_min_fan_speed: parseInt(document.getElementById("filament-cooling-min").value, 10) || 0,
        cooling_max_fan_speed: parseInt(document.getElementById("filament-cooling-max").value, 10) || 100,
        seam_position: document.getElementById("filament-seam-position").value,
        seam_gap: parseFloat(document.getElementById("filament-seam-gap").value) || 0,
        scarf_enabled: document.getElementById("filament-scarf-enabled").checked ? 1 : 0,
        scarf_conditional: document.getElementById("filament-scarf-conditional").checked ? 1 : 0,
        scarf_angle_threshold: parseInt(document.getElementById("filament-scarf-angle").value, 10) || 155,
        scarf_length: parseFloat(document.getElementById("filament-scarf-length").value) || 20.0,
        scarf_steps: parseInt(document.getElementById("filament-scarf-steps").value, 10) || 10,
        scarf_speed: parseInt(document.getElementById("filament-scarf-speed").value, 10) || 100,
        retract_length: parseFloat(document.getElementById("filament-retract-length").value) || 0,
        retract_speed: parseInt(document.getElementById("filament-retract-speed").value, 10) || 45,
        retract_lift_z: parseFloat(document.getElementById("filament-retract-lift-z").value) || 0,
        wipe_enabled: document.getElementById("filament-wipe-enabled").checked ? 1 : 0,
        wipe_distance: parseFloat(document.getElementById("filament-wipe-distance").value) || 1.5,
        wipe_speed: parseInt(document.getElementById("filament-wipe-speed").value, 10) || 40,
        wipe_retract_before: document.getElementById("filament-wipe-retract-before").checked ? 1 : 0,
        notes: document.getElementById("filament-notes").value.trim(),
    };
}

function filamentFillForm(p) {
    document.getElementById("filament-id").value = p.id || "";
    document.getElementById("filament-name").value = p.name || "";
    document.getElementById("filament-brand").value = p.brand || "";
    document.getElementById("filament-material").value = p.material || "";
    document.getElementById("filament-color").value = p.color || "#FFFFFF";
    document.getElementById("filament-nozzle-temp-other").value = p.nozzle_temp_other_layer ?? p.nozzle_temp ?? 220;
    document.getElementById("filament-nozzle-temp-first").value =
        p.nozzle_temp_first_layer ?? (p.nozzle_temp_other_layer ?? p.nozzle_temp ?? 220) + 5;
    document.getElementById("filament-bed-temp-other").value = p.bed_temp_other_layer ?? p.bed_temp ?? 60;
    document.getElementById("filament-bed-temp-first").value =
        p.bed_temp_first_layer ?? (p.bed_temp_other_layer ?? p.bed_temp ?? 60) + 5;
    document.getElementById("filament-flow-rate").value = p.flow_rate ?? 1.0;
    document.getElementById("filament-diameter").value = p.filament_diameter ?? 1.75;
    document.getElementById("filament-pressure-advance").value = p.pressure_advance ?? 0;
    document.getElementById("filament-max-vol-speed").value = p.max_volumetric_speed ?? 15;
    document.getElementById("filament-travel-speed").value = p.travel_speed ?? 120;
    document.getElementById("filament-perimeter-speed").value = p.perimeter_speed ?? 60;
    document.getElementById("filament-infill-speed").value = p.infill_speed ?? 80;
    document.getElementById("filament-cooling-enabled").checked = !!p.cooling_enabled;
    document.getElementById("filament-cooling-min").value = p.cooling_min_fan_speed ?? 0;
    document.getElementById("filament-cooling-max").value = p.cooling_max_fan_speed ?? 100;
    document.getElementById("filament-seam-position").value = p.seam_position || "aligned";
    document.getElementById("filament-seam-gap").value = p.seam_gap ?? 0;
    document.getElementById("filament-scarf-enabled").checked = !!p.scarf_enabled;
    document.getElementById("filament-scarf-conditional").checked = !!p.scarf_conditional;
    document.getElementById("filament-scarf-angle").value = p.scarf_angle_threshold ?? 155;
    document.getElementById("filament-scarf-length").value = p.scarf_length ?? 20;
    document.getElementById("filament-scarf-steps").value = p.scarf_steps ?? 10;
    document.getElementById("filament-scarf-speed").value = p.scarf_speed ?? 100;
    document.getElementById("filament-retract-length").value = p.retract_length ?? 0.8;
    document.getElementById("filament-retract-speed").value = p.retract_speed ?? 45;
    document.getElementById("filament-retract-lift-z").value = p.retract_lift_z ?? 0;
    document.getElementById("filament-wipe-enabled").checked = !!p.wipe_enabled;
    document.getElementById("filament-wipe-distance").value = p.wipe_distance ?? 1.5;
    document.getElementById("filament-wipe-speed").value = p.wipe_speed ?? 40;
    document.getElementById("filament-wipe-retract-before").checked = !!p.wipe_retract_before;
    document.getElementById("filament-notes").value = p.notes || "";
    // Sync conditional sub-section visibility
    filamentToggleScarf();
    filamentToggleWipe();
}

function filamentOpenNew() {
    filamentFillForm({});
    document.getElementById("filamentModalLabel").textContent = "New Filament Profile";
    if (bsFilamentModal) bsFilamentModal.show();
}

function filamentOpenEdit(profile) {
    filamentFillForm(profile);
    document.getElementById("filamentModalLabel").textContent = "Edit Filament Profile";
    if (bsFilamentModal) bsFilamentModal.show();
}

let _filamentSortAsc = true;
let _filamentAllProfiles = [];
let _filamentSwapToken = null;
let _filamentSwapMode = null;
let _filamentSwapPollHandle = null;
let _filamentSwapPauseCountdownHandle = null;
let _filamentServiceTemps = {
    nozzleCurrent: null,
    nozzleTarget: null,
    bedCurrent: null,
    bedTarget: null,
};
let _filamentSwapSettings = {
    allow_legacy_swap: false,
    manual_swap_preheat_temp_c: 180,
    quick_move_length_mm: 40,
    swap_prime_length_mm: 10,
    swap_unload_length_mm: 40,
    swap_load_length_mm: 120,
    swap_home_pause_s: 70,
};

function filamentFindProfileById(profileId) {
    const id = parseInt(profileId, 10);
    if (!Number.isFinite(id)) return null;
    return _filamentAllProfiles.find((p) => parseInt(p.id, 10) === id) || null;
}

function renderFilamentServiceTemps() {
    const nozzleCurrentEl = document.getElementById("filament-service-nozzle-current");
    const nozzleTargetEl = document.getElementById("filament-service-nozzle-target");
    const bedCurrentEl = document.getElementById("filament-service-bed-current");
    const bedTargetEl = document.getElementById("filament-service-bed-target");
    if (!nozzleCurrentEl || !nozzleTargetEl || !bedCurrentEl || !bedTargetEl) {
        return;
    }
    nozzleCurrentEl.textContent = formatServiceTempValue(_filamentServiceTemps.nozzleCurrent);
    nozzleTargetEl.textContent = `Target: ${formatServiceTempValue(_filamentServiceTemps.nozzleTarget)}`;
    bedCurrentEl.textContent = formatServiceTempValue(_filamentServiceTemps.bedCurrent);
    bedTargetEl.textContent = `Target: ${formatServiceTempValue(_filamentServiceTemps.bedTarget)}`;
}

export function updateFilamentServiceTemps(partial = {}) {
    if (!partial || typeof partial !== "object") {
        return;
    }
    const keys = ["nozzleCurrent", "nozzleTarget", "bedCurrent", "bedTarget"];
    keys.forEach((key) => {
        if (Object.prototype.hasOwnProperty.call(partial, key)) {
            _filamentServiceTemps[key] = partial[key];
        }
    });
    renderFilamentServiceTemps();
}

function filamentServiceTemp(profile) {
    if (!profile) return "";
    return profile.nozzle_temp_other_layer ?? profile.nozzle_temp_first_layer ?? profile.nozzle_temp ?? "";
}

function filamentSetServiceStatus(message, level = "secondary") {
    const statusEl = document.getElementById("filament-service-status");
    if (!statusEl) return;
    statusEl.className = `alert alert-${level} py-2 small mb-3`;
    statusEl.textContent = message;
}

function filamentSetSwapSettingsStatus(message, level = "muted") {
    const el = document.getElementById("filament-swap-settings-status");
    if (!el) return;
    el.className = level === "muted" ? "text-muted small" : `text-${level} small`;
    el.textContent = message || "";
}

function filamentSetTableMessage(message, tone = "muted") {
    const tbody = document.getElementById("filaments-tbody");
    if (!tbody) return;
    const textClass = tone === "danger" ? "text-danger" : "text-muted";
    tbody.innerHTML = `<tr><td colspan="8" class="text-center ${textClass} py-4">${escapeHtml(message)}</td></tr>`;
}

function filamentSetSwapStateMessage(message) {
    const stateEl = document.getElementById("filament-swap-state");
    if (!stateEl) return;
    stateEl.textContent = message || "";
}

async function filamentJsonRequest(url, options = {}, fallbackMessage = "Request failed") {
    const { resp, data } = await apiFetch(url, options);
    if (!resp.ok) {
        throw new Error(data.error || `${fallbackMessage} (HTTP ${resp.status})`);
    }
    return data;
}

function filamentPopulateSelect(selectId, selectedValue = "") {
    const select = document.getElementById(selectId);
    if (!select) return;
    const previous = String(selectedValue || select.value || "");
    select.innerHTML = '<option value="">Select profile...</option>';
    _filamentAllProfiles.forEach((p) => {
        const option = document.createElement("option");
        option.value = String(p.id);
        const temp = filamentServiceTemp(p);
        option.textContent = temp ? `${p.name} (${temp}°C)` : p.name;
        if (option.value === previous) option.selected = true;
        select.appendChild(option);
    });
}

function filamentSyncQuickServiceTemp() {
    const profile = filamentFindProfileById(document.getElementById("filament-service-profile")?.value);
    const tempEl = document.getElementById("filament-service-temp");
    if (!tempEl) return;
    tempEl.value = profile ? filamentServiceTemp(profile) : "";
}

function filamentUpdateSwapModeUi() {
    const legacyEnabled = !!_filamentSwapSettings.allow_legacy_swap;
    [
        "filament-swap-unload-profile",
        "filament-swap-load-profile",
        "filament-swap-prime-length",
        "filament-swap-unload-length",
        "filament-swap-load-length",
        "filament-swap-home-pause",
    ].forEach((id) => {
        const el = document.getElementById(id);
        if (el) el.disabled = !legacyEnabled;
    });

    const stateEl = document.getElementById("filament-swap-state");
    if (!stateEl || _filamentSwapToken) return;

    if (legacyEnabled) {
        stateEl.textContent =
            "Guided automatic swap enabled. Start Swap will heat, home, raise Z, prime, retract, and then wait for you to load the new filament.";
    } else {
        stateEl.textContent = `Recommended guided swap enabled. Start Swap will preheat to ${_filamentSwapSettings.manual_swap_preheat_temp_c}°C and wait for a manual filament change.`;
    }
}

async function filamentLoadSwapSettings() {
    try {
        const { resp, data } = await apiFetch(withActivePrinterQuery("/api/settings/filament-service"), {
            strict: "always",
        });
        if (!resp.ok) {
            filamentSetSwapSettingsStatus(
                data.error || `Failed to load swap settings (HTTP ${resp.status})`,
                "danger",
            );
            return;
        }
        _filamentSwapSettings = data.filament_service || _filamentSwapSettings;
        const quickLengthEl = document.getElementById("filament-service-length");
        const tempEl = document.getElementById("filament-manual-swap-temp");
        const legacyEl = document.getElementById("filament-allow-legacy-swap");
        const primeLengthEl = document.getElementById("filament-swap-prime-length");
        const unloadLengthEl = document.getElementById("filament-swap-unload-length");
        const loadLengthEl = document.getElementById("filament-swap-load-length");
        const homePauseEl = document.getElementById("filament-swap-home-pause");
        if (quickLengthEl) quickLengthEl.value = _filamentSwapSettings.quick_move_length_mm ?? 40;
        if (tempEl) tempEl.value = _filamentSwapSettings.manual_swap_preheat_temp_c ?? 180;
        if (legacyEl) legacyEl.checked = !!_filamentSwapSettings.allow_legacy_swap;
        if (primeLengthEl) primeLengthEl.value = _filamentSwapSettings.swap_prime_length_mm ?? 10;
        if (unloadLengthEl) unloadLengthEl.value = _filamentSwapSettings.swap_unload_length_mm ?? 40;
        if (loadLengthEl) loadLengthEl.value = _filamentSwapSettings.swap_load_length_mm ?? 120;
        if (homePauseEl) homePauseEl.value = _filamentSwapSettings.swap_home_pause_s ?? 70;
        filamentUpdateSwapModeUi();
        filamentSetSwapSettingsStatus(
            _filamentSwapSettings.allow_legacy_swap
                ? "Guided automatic swap is enabled."
                : "Recommended manual swap is enabled.",
            "muted",
        );
    } catch (err) {
        filamentSetSwapSettingsStatus(`Failed to load swap settings: ${err}`, "danger");
    }
}

function filamentStartSwapPolling() {
    if (_filamentSwapPollHandle) return;
    _filamentSwapPollHandle = window.setInterval(() => {
        filamentRefreshSwapState();
    }, 2000);
}

function filamentStopSwapPolling() {
    if (_filamentSwapPollHandle) {
        window.clearInterval(_filamentSwapPollHandle);
        _filamentSwapPollHandle = null;
    }
}

function filamentSetHomePauseCountdown(swap) {
    const el = document.getElementById("filament-swap-home-pause-countdown");
    if (_filamentSwapPauseCountdownHandle) {
        window.clearInterval(_filamentSwapPauseCountdownHandle);
        _filamentSwapPauseCountdownHandle = null;
    }
    if (!el) return;

    const deadline = swap && swap.phase === "homing" ? Number(swap.home_pause_until) : NaN;
    if (!Number.isFinite(deadline) || deadline <= 0) {
        el.classList.add("d-none");
        el.textContent = "Remaining: --";
        return;
    }

    const render = () => {
        const remaining = Math.max(0, Math.ceil(deadline - Date.now() / 1000));
        el.textContent = `Remaining: ${remaining}s`;
        el.classList.remove("d-none");
        if (remaining <= 0 && _filamentSwapPauseCountdownHandle) {
            window.clearInterval(_filamentSwapPauseCountdownHandle);
            _filamentSwapPauseCountdownHandle = null;
        }
    };
    render();
    _filamentSwapPauseCountdownHandle = window.setInterval(render, 1000);
}

function filamentUpdateSwapState(data) {
    const stateEl = document.getElementById("filament-swap-state");
    const startBtn = document.getElementById("filament-swap-start-btn");
    const confirmBtn = document.getElementById("filament-swap-confirm-btn");
    const cancelBtn = document.getElementById("filament-swap-cancel-btn");
    const swap = data && data.pending ? data.swap : null;
    const previousSwapToken = _filamentSwapToken;
    const previousSwapMode = _filamentSwapMode;
    const running =
        swap &&
        [
            "homing",
            "heating_unload",
            "priming_unload",
            "unloading",
            "heating_load",
            "loading",
            "cooling_down",
        ].includes(swap.phase);

    _filamentSwapToken = swap ? swap.token : null;
    _filamentSwapMode = swap ? swap.mode : null;
    filamentSetHomePauseCountdown(swap);

    if (startBtn) startBtn.disabled = !!swap;
    if (confirmBtn) confirmBtn.disabled = !swap || running;
    if (cancelBtn) cancelBtn.disabled = !swap;

    if (swap) {
        filamentStartSwapPolling();
    } else {
        filamentStopSwapPolling();
    }

    if (!stateEl) return;
    if (!swap) {
        if (previousSwapToken) {
            const message =
                data?.message ||
                (previousSwapMode === "legacy"
                    ? "Filament changed. Nozzle heater turned off."
                    : "Manual filament swap complete.");
            filamentSetSwapStateMessage(message);
            filamentSetServiceStatus(message, previousSwapMode === "legacy" ? "success" : "secondary");
        } else {
            filamentUpdateSwapModeUi();
        }
        return;
    }

    if (swap.mode === "manual") {
        stateEl.textContent =
            swap.message || `Manual swap pending. Nozzle preheating to ${swap.manual_swap_preheat_temp_c}°C.`;
        return;
    }

    stateEl.textContent =
        swap.message ||
        `Pending swap: unload ${swap.unload_profile_name} (${swap.unload_length_mm} mm @ ${swap.unload_temp_c}°C), ` +
            `then load ${swap.load_profile_name} (${swap.load_length_mm} mm @ ${swap.load_temp_c}°C).`;
}

async function filamentRefreshSwapState() {
    try {
        const data = await filamentJsonRequest(
            withActivePrinterQuery("/api/filaments/service/swap"),
            {},
            "Failed to load swap state",
        );
        filamentUpdateSwapState(data);
    } catch (err) {
        console.warn("Filament swap state refresh failed:", err);
        if (_filamentSwapToken) {
            filamentSetSwapStateMessage(
                `Swap status refresh failed: ${err.message}. The last known state may be stale.`,
            );
        }
    }
}

async function filamentServiceRequest(url, payload) {
    return filamentJsonRequest(
        withActivePrinterQuery(url),
        {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload || {}),
        },
        "Filament service request failed",
    );
}

function _renderFilaments() {
    const tbody = document.getElementById("filaments-tbody");
    if (!tbody) return;
    const query = (document.getElementById("filament-search")?.value || "").toLowerCase().trim();
    let profiles = _filamentAllProfiles.slice();
    if (query) {
        profiles = profiles.filter(
            (p) =>
                (p.name || "").toLowerCase().includes(query) ||
                (p.material || "").toLowerCase().includes(query) ||
                (p.brand || "").toLowerCase().includes(query),
        );
    }
    profiles.sort((a, b) => {
        const cmp = (a.name || "").localeCompare(b.name || "");
        return _filamentSortAsc ? cmp : -cmp;
    });
    if (profiles.length === 0) {
        filamentSetTableMessage("No filament profiles found.");
        return;
    }
    tbody.innerHTML = "";
    profiles.forEach((p) => {
        const safeName = escapeHtml(p.name);
        const safeMaterial = escapeHtml(p.material || "");
        const safeBrand = escapeHtml(p.brand || "");
        const safeId = parseInt(p.id, 10);
        const dotColor = /^#[0-9A-Fa-f]{6}$/.test(p.color || "") ? p.color : "#FFFFFF";
        const colorDot = `<span style="display:inline-block;width:1.1rem;height:1.1rem;border-radius:50%;background:${dotColor};border:1px solid #aaa;vertical-align:middle;box-shadow:inset 0 0 0 1px rgba(0,0,0,0.08);"></span>`;
        const tr = document.createElement("tr");
        tr.innerHTML = `
                        <td class="text-center">${colorDot}</td>
                        <td class="fw-semibold">${safeName}</td>
                        <td>${safeMaterial}</td>
                        <td class="text-muted small">${safeBrand}</td>
                        <td>${p.nozzle_temp_other_layer ?? p.nozzle_temp ?? "-"}&thinsp;°C</td>
                        <td>${p.bed_temp_other_layer ?? p.bed_temp ?? "-"}&thinsp;°C</td>
                        <td>${escapeHtml(p.filament_diameter)}&thinsp;mm</td>
                        <td class="text-end" style="white-space:nowrap;">
                            <div class="d-flex gap-1 justify-content-end">
                                <button class="btn btn-sm btn-outline-secondary filament-edit" data-id="${safeId}" title="Edit">
                                    <i class="bi bi-pencil"></i>
                                </button>
                                <button class="btn btn-sm btn-outline-info filament-duplicate" data-id="${safeId}" title="Duplicate">
                                    <i class="bi bi-files"></i>
                                </button>
                                <button class="btn btn-sm btn-outline-warning filament-preheat" data-id="${safeId}" title="Preheat printer to these temperatures">
                                    <i class="bi bi-thermometer-half"></i>
                                </button>
                                <button class="btn btn-sm btn-outline-danger filament-delete" data-id="${safeId}" title="Delete">
                                    <i class="bi bi-trash"></i>
                                </button>
                            </div>
                        </td>`;
        tr.querySelector(".filament-edit").addEventListener("click", () => filamentOpenEdit(p));
        tr.querySelector(".filament-duplicate").addEventListener("click", async () => {
            try {
                await filamentJsonRequest(
                    `/api/filaments/${safeId}/duplicate`,
                    { method: "POST" },
                    "Failed to duplicate filament profile",
                );
                await loadFilaments();
                flash_message(`Created a copy of "${p.name}".`, "success");
            } catch (err) {
                flash_message(`Duplicate failed: ${err.message}`, "danger");
            }
        });
        tr.querySelector(".filament-preheat").addEventListener("click", async () => {
            const nozzle = p.nozzle_temp_first_layer ?? p.nozzle_temp_other_layer ?? p.nozzle_temp ?? "?";
            const bed = p.bed_temp_first_layer ?? p.bed_temp_other_layer ?? p.bed_temp ?? "?";
            if (!confirm(`Preheat printer for ${p.name}?\nNozzle: ${nozzle}°C, Bed: ${bed}°C`)) return;
            try {
                await filamentJsonRequest(
                    withActivePrinterQuery(`/api/filaments/${safeId}/apply`),
                    { method: "POST" },
                    "Failed to preheat filament profile",
                );
                filamentSetServiceStatus(
                    `Preheating ${p.name}: nozzle ${nozzle}\u00B0C, bed ${bed}\u00B0C.`,
                    "warning",
                );
            } catch (err) {
                filamentSetServiceStatus(`Preheat failed: ${err.message}`, "danger");
                flash_message(`Preheat failed: ${err.message}`, "danger");
            }
        });
        tr.querySelector(".filament-delete").addEventListener("click", async () => {
            if (!confirm(`Delete filament profile "${p.name}"?`)) return;
            try {
                await filamentJsonRequest(
                    `/api/filaments/${safeId}`,
                    { method: "DELETE" },
                    "Failed to delete filament profile",
                );
                await loadFilaments();
                flash_message(`Deleted filament profile "${p.name}".`, "success");
            } catch (err) {
                flash_message(`Delete failed: ${err.message}`, "danger");
            }
        });
        tbody.appendChild(tr);
    });
}

async function loadFilaments() {
    filamentSetTableMessage("Loading filament profiles...");
    try {
        const data = await filamentJsonRequest("/api/filaments", {}, "Failed to load filament profiles");
        _filamentAllProfiles = data.filaments || [];
        filamentPopulateSelect("filament-service-profile");
        filamentPopulateSelect("filament-swap-unload-profile");
        filamentPopulateSelect("filament-swap-load-profile");
        filamentSyncQuickServiceTemp();
        _renderFilaments();
    } catch (err) {
        _filamentAllProfiles = [];
        filamentPopulateSelect("filament-service-profile");
        filamentPopulateSelect("filament-swap-unload-profile");
        filamentPopulateSelect("filament-swap-load-profile");
        filamentSyncQuickServiceTemp();
        filamentSetTableMessage(`Failed to load filament profiles. ${err.message}`, "danger");
        flash_message(`Failed to load filament profiles: ${err.message}`, "danger");
    }
}

let filamentSortBtn;

let filamentSearch;

let filamentServiceProfile;

let filamentServicePreheatBtn;

let filamentServiceExtrudeBtn;

let filamentServiceRetractBtn;

let filamentServiceCooldownBtn;

let filamentSwapStartBtn;

let filamentSwapConfirmBtn;

let filamentSwapCancelBtn;

let filamentSaveSwapSettingsBtn;

let filamentOpenSwapAdvancedBtn;

let filamentAllowLegacySwap;

let filamentSaveBtn;

let filamentNewBtn;

let scarfEnabledEl;

let wipeEnabledEl;

let filamentsTabBtn;

export function init() {
    /**
     * Filament Profiles
     */
    filamentModal = document.getElementById("filamentModal");
    bsFilamentModal = filamentModal ? new bootstrap.Modal(filamentModal) : null;

    // Sort button
    filamentSortBtn = document.getElementById("filament-sort-btn");
    if (filamentSortBtn) {
        filamentSortBtn.addEventListener("click", function () {
            _filamentSortAsc = !_filamentSortAsc;
            const icon = document.getElementById("filament-sort-icon");
            if (icon) {
                icon.className = _filamentSortAsc ? "bi bi-sort-alpha-down" : "bi bi-sort-alpha-up";
            }
            _renderFilaments();
        });
    }

    // Search input
    filamentSearch = document.getElementById("filament-search");
    if (filamentSearch) {
        filamentSearch.addEventListener("input", function () {
            _renderFilaments();
        });
    }

    filamentServiceProfile = document.getElementById("filament-service-profile");
    if (filamentServiceProfile) {
        filamentServiceProfile.addEventListener("change", filamentSyncQuickServiceTemp);
    }

    filamentServicePreheatBtn = document.getElementById("filament-service-preheat-btn");
    if (filamentServicePreheatBtn) {
        filamentServicePreheatBtn.addEventListener("click", async function () {
            const profileId = document.getElementById("filament-service-profile")?.value;
            if (!profileId) {
                filamentSetServiceStatus("Select a filament profile first.", "warning");
                return;
            }
            try {
                const res = await filamentServiceRequest("/api/filaments/service/preheat", {
                    profile_id: parseInt(profileId, 10),
                });
                filamentSetServiceStatus(`Preheating ${res.profile_name} to ${res.target_temp_c}°C.`, "warning");
            } catch (err) {
                filamentSetServiceStatus(`Preheat failed: ${err.message}`, "danger");
            }
        });
    }

    filamentServiceExtrudeBtn = document.getElementById("filament-service-extrude-btn");
    if (filamentServiceExtrudeBtn) {
        filamentServiceExtrudeBtn.addEventListener("click", async function () {
            const profileId = document.getElementById("filament-service-profile")?.value;
            const lengthMm = parseFloat(document.getElementById("filament-service-length")?.value || "0");
            if (!profileId) {
                filamentSetServiceStatus("Select a filament profile first.", "warning");
                return;
            }
            try {
                const res = await filamentServiceRequest("/api/filaments/service/move", {
                    profile_id: parseInt(profileId, 10),
                    action: "extrude",
                    length_mm: lengthMm,
                });
                filamentSetServiceStatus(
                    `Extruding ${res.length_mm} mm with ${res.profile_name} at ${res.target_temp_c}°C.`,
                    "success",
                );
            } catch (err) {
                filamentSetServiceStatus(`Extrude failed: ${err.message}`, "danger");
            }
        });
    }

    filamentServiceRetractBtn = document.getElementById("filament-service-retract-btn");
    if (filamentServiceRetractBtn) {
        filamentServiceRetractBtn.addEventListener("click", async function () {
            const profileId = document.getElementById("filament-service-profile")?.value;
            const lengthMm = parseFloat(document.getElementById("filament-service-length")?.value || "0");
            if (!profileId) {
                filamentSetServiceStatus("Select a filament profile first.", "warning");
                return;
            }
            try {
                const res = await filamentServiceRequest("/api/filaments/service/move", {
                    profile_id: parseInt(profileId, 10),
                    action: "retract",
                    length_mm: lengthMm,
                });
                filamentSetServiceStatus(
                    `Retracting ${res.length_mm} mm with ${res.profile_name} at ${res.target_temp_c}°C.`,
                    "secondary",
                );
            } catch (err) {
                filamentSetServiceStatus(`Retract failed: ${err.message}`, "danger");
            }
        });
    }

    filamentServiceCooldownBtn = document.getElementById("filament-service-cooldown-btn");
    if (filamentServiceCooldownBtn) {
        filamentServiceCooldownBtn.addEventListener("click", function () {
            sendPrinterGCode("M104 S0\nM140 S0\nM106 S0");
            filamentSetServiceStatus("Cooldown sent: nozzle, bed and fan set to 0.", "secondary");
        });
    }

    filamentSwapStartBtn = document.getElementById("filament-swap-start-btn");
    if (filamentSwapStartBtn) {
        filamentSwapStartBtn.addEventListener("click", async function () {
            let keepStartDisabled = false;
            this.disabled = true;
            try {
                const legacyEnabled = !!document.getElementById("filament-allow-legacy-swap")?.checked;
                const manualTempC = parseInt(document.getElementById("filament-manual-swap-temp")?.value || "180", 10);
                let payload = {
                    allow_legacy_swap: legacyEnabled,
                    manual_swap_preheat_temp_c: manualTempC,
                };
                if (legacyEnabled) {
                    const unloadProfileId = parseInt(
                        document.getElementById("filament-swap-unload-profile")?.value || "",
                        10,
                    );
                    const loadProfileId = parseInt(
                        document.getElementById("filament-swap-load-profile")?.value || "",
                        10,
                    );
                    const primeLengthMm = parseFloat(
                        document.getElementById("filament-swap-prime-length")?.value || "0",
                    );
                    const unloadLengthMm = parseFloat(
                        document.getElementById("filament-swap-unload-length")?.value || "0",
                    );
                    const loadLengthMm = parseFloat(document.getElementById("filament-swap-load-length")?.value || "0");
                    const homePauseS = parseFloat(document.getElementById("filament-swap-home-pause")?.value || "70");
                    if (!Number.isFinite(unloadProfileId) || !Number.isFinite(loadProfileId)) {
                        filamentSetServiceStatus("Select unload and load profiles first.", "warning");
                        return;
                    }
                    if (
                        !window.confirm(
                            "Guided automatic swap will home the printer first. Make sure the bed and toolhead path are clear before starting.",
                        )
                    ) {
                        return;
                    }
                    payload = {
                        ...payload,
                        unload_profile_id: unloadProfileId,
                        load_profile_id: loadProfileId,
                        prime_length_mm: primeLengthMm,
                        unload_length_mm: unloadLengthMm,
                        load_length_mm: loadLengthMm,
                        home_pause_s: homePauseS,
                    };
                }
                filamentSetServiceStatus(
                    legacyEnabled
                        ? "Guided automatic swap started. Heating, homing, and raising Z before unload..."
                        : `Recommended guided swap started. Preheating to ${manualTempC}°C...`,
                    "warning",
                );
                const res = await filamentServiceRequest("/api/filaments/service/swap/start", payload);
                filamentUpdateSwapState(res);
                keepStartDisabled = !!res.pending;
                filamentSetServiceStatus(res.message, legacyEnabled ? "primary" : "warning");
            } catch (err) {
                filamentSetServiceStatus(`Swap start failed: ${err.message}`, "danger");
            } finally {
                if (!keepStartDisabled && !_filamentSwapToken) {
                    this.disabled = false;
                }
            }
        });
    }

    filamentSwapConfirmBtn = document.getElementById("filament-swap-confirm-btn");
    if (filamentSwapConfirmBtn) {
        filamentSwapConfirmBtn.addEventListener("click", async function () {
            try {
                filamentSetServiceStatus("Continuing swap...", "warning");
                const res = await filamentServiceRequest("/api/filaments/service/swap/confirm", {
                    token: _filamentSwapToken,
                });
                filamentUpdateSwapState(res);
                filamentSetServiceStatus(res.message, res.pending ? "warning" : "success");
            } catch (err) {
                filamentSetServiceStatus(`Swap confirm failed: ${err.message}`, "danger");
            }
        });
    }

    filamentSwapCancelBtn = document.getElementById("filament-swap-cancel-btn");
    if (filamentSwapCancelBtn) {
        filamentSwapCancelBtn.addEventListener("click", async function () {
            try {
                const res = await filamentServiceRequest("/api/filaments/service/swap/cancel", {
                    token: _filamentSwapToken,
                });
                filamentUpdateSwapState(res);
                filamentSetServiceStatus(res.message || "Filament swap cancelled.", "secondary");
            } catch (err) {
                filamentSetServiceStatus(`Swap cancel failed: ${err.message}`, "danger");
            }
        });
    }

    filamentSaveSwapSettingsBtn = document.getElementById("filament-save-swap-settings-btn");
    if (filamentSaveSwapSettingsBtn) {
        filamentSaveSwapSettingsBtn.addEventListener("click", async function () {
            const quickLengthEl = document.getElementById("filament-service-length");
            const tempEl = document.getElementById("filament-manual-swap-temp");
            const legacyEl = document.getElementById("filament-allow-legacy-swap");
            const primeLengthEl = document.getElementById("filament-swap-prime-length");
            const unloadLengthEl = document.getElementById("filament-swap-unload-length");
            const loadLengthEl = document.getElementById("filament-swap-load-length");
            const homePauseEl = document.getElementById("filament-swap-home-pause");
            const tempC = parseInt(tempEl?.value || "180", 10);
            try {
                const res = await filamentServiceRequest("/api/settings/filament-service", {
                    filament_service: {
                        allow_legacy_swap: !!legacyEl?.checked,
                        manual_swap_preheat_temp_c: tempC,
                        quick_move_length_mm: parseFloat(quickLengthEl?.value || "40"),
                        swap_prime_length_mm: parseFloat(primeLengthEl?.value || "10"),
                        swap_unload_length_mm: parseFloat(unloadLengthEl?.value || "40"),
                        swap_load_length_mm: parseFloat(loadLengthEl?.value || "120"),
                        swap_home_pause_s: parseFloat(homePauseEl?.value || "70"),
                    },
                });
                _filamentSwapSettings = res.filament_service || _filamentSwapSettings;
                if (quickLengthEl) quickLengthEl.value = _filamentSwapSettings.quick_move_length_mm ?? 40;
                if (tempEl) tempEl.value = _filamentSwapSettings.manual_swap_preheat_temp_c ?? 180;
                if (legacyEl) legacyEl.checked = !!_filamentSwapSettings.allow_legacy_swap;
                if (primeLengthEl) primeLengthEl.value = _filamentSwapSettings.swap_prime_length_mm ?? 10;
                if (unloadLengthEl) unloadLengthEl.value = _filamentSwapSettings.swap_unload_length_mm ?? 40;
                if (loadLengthEl) loadLengthEl.value = _filamentSwapSettings.swap_load_length_mm ?? 120;
                if (homePauseEl) homePauseEl.value = _filamentSwapSettings.swap_home_pause_s ?? 70;
                filamentUpdateSwapModeUi();
                filamentSetSwapSettingsStatus("Filament service settings saved.", "success");
            } catch (err) {
                filamentSetSwapSettingsStatus(`Failed to save filament service settings: ${err.message}`, "danger");
            }
        });
    }

    filamentOpenSwapAdvancedBtn = document.getElementById("filament-open-swap-advanced-btn");
    if (filamentOpenSwapAdvancedBtn) {
        filamentOpenSwapAdvancedBtn.addEventListener("click", async function () {
            this.disabled = true;
            try {
                const res = await filamentServiceRequest("/api/settings/filament-service/advanced/open", {});
                filamentSetSwapSettingsStatus(`Advanced command config opened: ${res.path}`, "success");
            } catch (err) {
                filamentSetSwapSettingsStatus(`Failed to open advanced command config: ${err.message}`, "danger");
            } finally {
                this.disabled = false;
            }
        });
    }

    filamentAllowLegacySwap = document.getElementById("filament-allow-legacy-swap");
    if (filamentAllowLegacySwap) {
        filamentAllowLegacySwap.addEventListener("change", function () {
            _filamentSwapSettings.allow_legacy_swap = !!this.checked;
            filamentUpdateSwapModeUi();
        });
    }

    // Save button: create or update
    filamentSaveBtn = document.getElementById("filament-save-btn");
    if (filamentSaveBtn) {
        filamentSaveBtn.addEventListener("click", async function () {
            const profileId = document.getElementById("filament-id").value;
            const payload = filamentReadForm();
            payload.name = String(payload.name || "").trim();
            if (!payload.name) {
                document.getElementById("filament-name").classList.add("is-invalid");
                flash_message("Filament profile name is required.", "warning");
                return;
            }
            document.getElementById("filament-name").classList.remove("is-invalid");

            const isNew = !profileId;
            const url = isNew ? "/api/filaments" : `/api/filaments/${profileId}`;
            const method = isNew ? "POST" : "PUT";
            try {
                await filamentJsonRequest(
                    url,
                    {
                        method: method,
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify(payload),
                    },
                    "Failed to save filament profile",
                );
                if (bsFilamentModal) bsFilamentModal.hide();
                await loadFilaments();
                flash_message(
                    isNew ? `Created filament profile "${payload.name}".` : `Saved filament profile "${payload.name}".`,
                    "success",
                );
            } catch (err) {
                flash_message(`Save failed: ${err.message}`, "danger");
            }
        });
    }

    filamentNewBtn = document.getElementById("filament-new-btn");
    if (filamentNewBtn) {
        filamentNewBtn.addEventListener("click", filamentOpenNew);
    }

    // Scarf sub-section toggle
    scarfEnabledEl = document.getElementById("filament-scarf-enabled");
    if (scarfEnabledEl) {
        scarfEnabledEl.addEventListener("change", filamentToggleScarf);
    }

    // Wipe sub-section toggle
    wipeEnabledEl = document.getElementById("filament-wipe-enabled");
    if (wipeEnabledEl) {
        wipeEnabledEl.addEventListener("change", filamentToggleWipe);
    }

    // Load when tab becomes active
    filamentsTabBtn = document.querySelector('button[data-bs-target="#filaments"]');
    if (filamentsTabBtn) {
        filamentsTabBtn.addEventListener("shown.bs.tab", function () {
            loadFilaments();
            filamentLoadSwapSettings();
            filamentRefreshSwapState();
        });
        filamentsTabBtn.addEventListener("hidden.bs.tab", function () {
            filamentStopSwapPolling();
        });
    }
}
