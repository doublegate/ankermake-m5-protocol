// Timelapse and Snapshots tabs: videos, snapshot collections and timelapse controls.
import { withActivePrinterQuery } from "../core/printer.js";
import { flash_message } from "../core/ui.js";
import { escapeHtml, formatSize, whenVisible } from "../core/util.js";
import { _timelapseRuntime, loadPrinterRuntimeState } from "./home.js";
import { sendTimelapseCurrentAction } from "./home-camera.js";

let _timelapseSnapshotCollections = [];
let _timelapseSelectedCollectionId = null;
let _timelapseSelectedFrameName = null;
const selectedTimelapseFiles = new Set();

function getTimelapseSnapshotCollection(id) {
    return _timelapseSnapshotCollections.find((collection) => collection.id === id) || null;
}

function configureTimelapseSnapshotDeleteButton(mode, options = {}) {
    const deleteBtn = document.getElementById("timelapse-snapshot-delete");
    if (!deleteBtn) return;

    const enabled = options.enabled === true;
    deleteBtn.disabled = !enabled;
    deleteBtn.dataset.mode = mode || "frame";
    deleteBtn.innerHTML =
        mode === "collection"
            ? '<i class="bi bi-trash"></i> Discard Capture'
            : '<i class="bi bi-trash"></i> Delete';

    if (options.collectionId) {
        deleteBtn.dataset.collection = options.collectionId;
    } else {
        deleteBtn.removeAttribute("data-collection");
    }

    if (options.filename) {
        deleteBtn.dataset.file = options.filename;
    } else {
        deleteBtn.removeAttribute("data-file");
    }
}

function clearTimelapseSnapshotPreview(message) {
    const imageEl = document.getElementById("timelapse-snapshot-image");
    const placeholder = document.getElementById("timelapse-snapshot-placeholder");
    const placeholderText = document.getElementById("timelapse-snapshot-placeholder-text");
    const titleEl = document.getElementById("timelapse-snapshot-title");
    const subtitleEl = document.getElementById("timelapse-snapshot-subtitle");
    const metaEl = document.getElementById("timelapse-snapshot-meta");
    const downloadEl = document.getElementById("timelapse-snapshot-download");
    const deleteBtn = document.getElementById("timelapse-snapshot-delete");

    if (imageEl) {
        imageEl.onload = null;
        imageEl.onerror = null;
        imageEl.removeAttribute("src");
        imageEl.style.display = "none";
    }
    if (placeholderText && message) {
        placeholderText.textContent = message;
    }
    if (placeholder) {
        placeholder.style.display = "";
    }
    if (titleEl) titleEl.textContent = "Snapshot Viewer";
    if (subtitleEl) {
        subtitleEl.textContent = "Select a saved snapshot to preview.";
        subtitleEl.style.display = "";
    }
    if (metaEl) {
        metaEl.textContent = "";
        metaEl.style.display = "none";
    }
    if (downloadEl) {
        downloadEl.classList.add("disabled");
        downloadEl.setAttribute("href", "#");
        downloadEl.removeAttribute("download");
    }
    configureTimelapseSnapshotDeleteButton("frame", { enabled: false });
}

function getSnapshotCollectionStateSuffix(collection) {
    if (!collection) return "";
    if (collection.state === "capturing") return " (active)";
    if (collection.state === "resume_pending") return " (paused)";
    if (collection.state === "manual") return " (manual)";
    return "";
}

function getSnapshotCollectionSubtitle(collection) {
    if (!collection) return "";
    if (collection.state === "manual") {
        return collection.source_label ? `Manual snapshot from ${collection.source_label}.` : "Manual snapshot.";
    }
    if (collection.state === "capturing") {
        return "Timelapse capture in progress.";
    }
    if (collection.state === "resume_pending") {
        return "Timelapse capture is paused and still resumable.";
    }
    return collection.video_filename
        ? `Saved from timelapse ${collection.video_filename}.`
        : "Saved timelapse snapshot.";
}

function timelapseSelectSnapshot(collectionId, frameName) {
    const collection = getTimelapseSnapshotCollection(collectionId);
    const frame = collection ? (collection.frames || []).find((item) => item.filename === frameName) : null;
    const collectionSelect = document.getElementById("timelapse-snapshot-collection");
    const frameSelect = document.getElementById("timelapse-snapshot-select");
    const imageEl = document.getElementById("timelapse-snapshot-image");
    const placeholder = document.getElementById("timelapse-snapshot-placeholder");
    const titleEl = document.getElementById("timelapse-snapshot-title");
    const subtitleEl = document.getElementById("timelapse-snapshot-subtitle");
    const metaEl = document.getElementById("timelapse-snapshot-meta");
    const statusEl = document.getElementById("timelapse-snapshot-status");
    const downloadEl = document.getElementById("timelapse-snapshot-download");
    const deleteBtn = document.getElementById("timelapse-snapshot-delete");

    if (!collection || !frame) {
        _timelapseSelectedCollectionId = null;
        _timelapseSelectedFrameName = null;
        clearTimelapseSnapshotPreview("Select a saved snapshot to preview");
        if (statusEl && !_timelapseSnapshotCollections.length) {
            statusEl.textContent = "Saved timelapse and manual snapshots will appear here.";
        }
        return;
    }

    _timelapseSelectedCollectionId = collection.id;
    _timelapseSelectedFrameName = frame.filename;

    if (collectionSelect) collectionSelect.value = collection.id;
    if (frameSelect) frameSelect.value = frame.filename;

    if (titleEl) titleEl.textContent = collection.label || collection.id;
    if (subtitleEl) {
        const subtitle = getSnapshotCollectionSubtitle(collection);
        subtitleEl.textContent = subtitle;
        subtitleEl.style.display = subtitle ? "" : "none";
    }
    if (metaEl) {
        const created = frame.created_at ? new Date(frame.created_at).toLocaleString() : "-";
        metaEl.textContent = `${frame.filename} · ${created} · ${formatSize(frame.size_bytes)}`;
        metaEl.style.display = "";
    }
    if (statusEl) {
        if (collection.state === "manual") {
            statusEl.textContent = collection.source_label
                ? `Manual snapshot saved from ${collection.source_label}.`
                : "Manual snapshot saved.";
        } else if (collection.allow_delete) {
            statusEl.textContent = `${collection.frame_count} frame(s) available in this capture.`;
        } else if (collection.state === "capturing") {
            statusEl.textContent =
                "This capture is still running. Frames are view-only until the timelapse finishes.";
        } else if (collection.state === "resume_pending") {
            statusEl.textContent =
                "This paused capture is still resumable. Use Discard Capture if you want to remove it.";
        } else {
            statusEl.textContent =
                "This capture is still resumable. Frames are view-only until the timelapse is finalized.";
        }
    }
    if (imageEl) {
        imageEl.onload = function () {
            imageEl.style.display = "";
            if (placeholder) {
                placeholder.style.display = "none";
            }
        };
        imageEl.onerror = function () {
            clearTimelapseSnapshotPreview("Unable to load snapshot preview");
        };
        imageEl.src = withActivePrinterQuery(
            `/api/timelapse-snapshot/${encodeURIComponent(collection.id)}/${encodeURIComponent(frame.filename)}`,
        );
    }
    if (downloadEl) {
        downloadEl.classList.remove("disabled");
        downloadEl.href = withActivePrinterQuery(
            `/api/timelapse-snapshot/${encodeURIComponent(collection.id)}/${encodeURIComponent(frame.filename)}?download=1`,
        );
        downloadEl.setAttribute("download", frame.filename);
    }
    if (collection.state === "resume_pending") {
        configureTimelapseSnapshotDeleteButton("collection", {
            enabled: true,
            collectionId: collection.id,
        });
    } else {
        configureTimelapseSnapshotDeleteButton("frame", {
            enabled: !!collection.allow_delete,
            collectionId: collection.id,
            filename: frame.filename,
        });
    }
}

function renderTimelapseSnapshots() {
    const collectionSelect = document.getElementById("timelapse-snapshot-collection");
    const frameSelect = document.getElementById("timelapse-snapshot-select");
    const statusEl = document.getElementById("timelapse-snapshot-status");

    if (!collectionSelect || !frameSelect) return;

    collectionSelect.innerHTML = "";
    frameSelect.innerHTML = "";

    if (!_timelapseSnapshotCollections.length) {
        collectionSelect.innerHTML = '<option value="" selected>No snapshots available</option>';
        collectionSelect.disabled = true;
        frameSelect.innerHTML = '<option value="" selected>No snapshots available</option>';
        frameSelect.disabled = true;
        if (statusEl) {
            statusEl.textContent = "Saved timelapse and manual snapshots will appear here.";
        }
        clearTimelapseSnapshotPreview("Select a saved snapshot to preview");
        return;
    }

    collectionSelect.disabled = false;
    _timelapseSnapshotCollections.forEach((collection) => {
        const option = document.createElement("option");
        option.value = collection.id;
        const stateSuffix = getSnapshotCollectionStateSuffix(collection);
        option.textContent = `${collection.label || collection.id} · ${collection.frame_count} frame(s)${stateSuffix}`;
        collectionSelect.appendChild(option);
    });

    let selectedCollection = getTimelapseSnapshotCollection(_timelapseSelectedCollectionId);
    if (!selectedCollection) {
        selectedCollection = _timelapseSnapshotCollections[0];
        _timelapseSelectedCollectionId = selectedCollection.id;
    }
    collectionSelect.value = selectedCollection.id;

    const frames = Array.isArray(selectedCollection.frames) ? selectedCollection.frames : [];
    if (!frames.length) {
        frameSelect.innerHTML = '<option value="" selected>No snapshots available</option>';
        frameSelect.disabled = true;
        clearTimelapseSnapshotPreview("No snapshots available in this collection");
        return;
    }

    frameSelect.disabled = false;
    frames.forEach((frame) => {
        const option = document.createElement("option");
        option.value = frame.filename;
        const created = frame.created_at ? new Date(frame.created_at).toLocaleTimeString() : "-";
        option.textContent = `${frame.filename} · ${created}`;
        frameSelect.appendChild(option);
    });

    const selectedFrame =
        frames.find((frame) => frame.filename === _timelapseSelectedFrameName) || frames[frames.length - 1];
    timelapseSelectSnapshot(selectedCollection.id, selectedFrame.filename);
}

export function loadTimelapseSnapshots() {
    return fetch(withActivePrinterQuery("/api/timelapse-snapshots"))
        .then((r) => r.json())
        .then((data) => {
            _timelapseSnapshotCollections = Array.isArray(data.collections) ? data.collections : [];
            renderTimelapseSnapshots();
        })
        .catch((err) => console.error("Timelapse snapshot load failed:", err));
}

function clearTimelapseVideoPreview(message) {
    const headerEl = document.getElementById("timelapse-player-header");
    const placeholderEl = document.getElementById("timelapse-player-placeholder");
    const placeholderTextEl = document.getElementById("timelapse-player-placeholder-text");
    const videoEl = document.getElementById("timelapse-player");
    const titleEl = document.getElementById("timelapse-player-title");
    const metaEl = document.getElementById("timelapse-player-meta");
    const deleteBtn = document.getElementById("timelapse-player-delete");

    if (videoEl) {
        try {
            videoEl.pause();
        } catch (_err) {}
        videoEl.removeAttribute("src");
        videoEl.removeAttribute("data-file");
        videoEl.style.display = "none";
        videoEl.load();
    }
    if (headerEl) headerEl.style.display = "none";
    if (titleEl) titleEl.textContent = "";
    if (metaEl) {
        metaEl.textContent = "";
        metaEl.style.display = "none";
    }
    if (placeholderTextEl) {
        placeholderTextEl.textContent = message || "Select a video to play";
    }
    if (placeholderEl) placeholderEl.style.display = "";
    if (deleteBtn) deleteBtn.removeAttribute("data-file");

    document.querySelectorAll("#timelapse-list .list-group-item").forEach((el) => {
        el.classList.remove("active");
    });
}

function timelapseSelectVideo(v) {
    const headerEl = document.getElementById("timelapse-player-header");
    const placeholderEl = document.getElementById("timelapse-player-placeholder");
    const videoEl = document.getElementById("timelapse-player");
    const titleEl = document.getElementById("timelapse-player-title");
    const metaEl = document.getElementById("timelapse-player-meta");
    const deleteBtn = document.getElementById("timelapse-player-delete");
    if (!videoEl) return;

    document.querySelectorAll("#timelapse-list .list-group-item").forEach((el) => {
        el.classList.toggle("active", el.dataset.file === v.filename);
    });

    if (titleEl) titleEl.textContent = v.filename;
    if (metaEl) {
        metaEl.textContent = `${v.created_at ? new Date(v.created_at).toLocaleString() : "-"} · ${formatSize(v.size_bytes)}`;
        metaEl.style.display = "";
    }

    if (deleteBtn) deleteBtn.dataset.file = v.filename;
    videoEl.dataset.file = v.filename;
    videoEl.src = withActivePrinterQuery(`/api/timelapse/${encodeURIComponent(v.filename)}`);
    videoEl.style.display = "";
    videoEl.load();

    if (headerEl) headerEl.style.display = "";
    if (placeholderEl) placeholderEl.style.display = "none";
}

function updateTimelapseSelectionUi() {
    const count = selectedTimelapseFiles.size;
    const deleteButton = $("#timelapse-delete-selected");
    deleteButton
        .prop("disabled", count === 0)
        .html(`<i class="bi bi-trash3"></i> Delete Selected${count > 0 ? ` (${count})` : ""}`);

    const checkboxes = $(".timelapse-select-checkbox");
    const checked = checkboxes.filter(function () {
        return $(this).prop("checked");
    });
    const selectAll = $("#timelapse-select-all");
    if (selectAll.length) {
        const selectAllEl = selectAll.get(0);
        selectAll.prop("checked", checkboxes.length > 0 && checked.length === checkboxes.length);
        selectAll.prop("disabled", checkboxes.length === 0);
        if (selectAllEl) {
            selectAllEl.indeterminate = checked.length > 0 && checked.length < checkboxes.length;
        }
    }
}

async function deleteTimelapseFile(file) {
    const resp = await fetch(withActivePrinterQuery(`/api/timelapse/${encodeURIComponent(file)}`), {
        method: "DELETE",
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
        throw new Error(data.error || `HTTP ${resp.status}`);
    }
    selectedTimelapseFiles.delete(file);
    const videoEl = document.getElementById("timelapse-player");
    if (videoEl && (videoEl.dataset.file || "") === file) {
        clearTimelapseVideoPreview("Select a video to play");
    }
    return data;
}

function loadTimelapses() {
    fetch(withActivePrinterQuery("/api/timelapses"))
        .then((r) => r.json())
        .then((data) => {
            const banner = document.getElementById("timelapse-disabled-banner");
            const list = document.getElementById("timelapse-list");
            const videoEl = document.getElementById("timelapse-player");
            const currentFile = videoEl ? videoEl.dataset.file || "" : "";

            if (banner) banner.style.display = data.enabled ? "none" : "";
            if (!list) return;

            list.innerHTML = "";

            if (!Array.isArray(data.videos) || data.videos.length === 0) {
                selectedTimelapseFiles.clear();
                list.innerHTML = '<div class="text-center text-muted py-4">No timelapse videos yet</div>';
                clearTimelapseVideoPreview("Select a video to play");
                updateTimelapseSelectionUi();
                return;
            }

            let currentFileStillExists = false;
            const visibleFiles = new Set(data.videos.map((v) => v.filename));
            selectedTimelapseFiles.forEach((file) => {
                if (!visibleFiles.has(file)) {
                    selectedTimelapseFiles.delete(file);
                }
            });

            data.videos.forEach((v) => {
                const created = v.created_at ? new Date(v.created_at).toLocaleString() : "-";
                const safeFilename = escapeHtml(v.filename);
                const isChecked = selectedTimelapseFiles.has(v.filename);
                const item = document.createElement("div");
                item.className = "list-group-item list-group-item-action d-flex align-items-center py-2 px-3";
                item.dataset.file = v.filename;
                item.innerHTML = `
                        <div class="form-check me-2 flex-shrink-0">
                            <input type="checkbox" class="form-check-input timelapse-select-checkbox">
                        </div>
                        <div class="overflow-hidden me-2" style="cursor:pointer; flex:1; min-width:0;">
                            <div class="text-truncate fw-semibold small">${safeFilename}</div>
                            <div class="text-muted" style="font-size:0.75em;">${created} · ${formatSize(v.size_bytes)}</div>
                        </div>
                        <div class="d-flex gap-1 flex-shrink-0">
                            <a href="${withActivePrinterQuery(`/api/timelapse/${encodeURIComponent(v.filename)}`)}" class="btn btn-sm btn-outline-secondary" download title="Download">
                                <i class="bi bi-download"></i>
                            </a>
                            <button type="button" class="btn btn-sm btn-outline-danger timelapse-delete" title="Delete">
                                <i class="bi bi-trash"></i>
                            </button>
                        </div>`;

                item.querySelector(".timelapse-delete").dataset.file = v.filename;
                const checkbox = item.querySelector(".timelapse-select-checkbox");
                if (checkbox) {
                    checkbox.dataset.file = v.filename;
                    checkbox.checked = isChecked;
                    checkbox.setAttribute("aria-label", `Select ${v.filename}`);
                    checkbox.addEventListener("click", (event) => event.stopPropagation());
                }

                if (currentFile && currentFile === v.filename) {
                    item.classList.add("active");
                    currentFileStillExists = true;
                }

                item.querySelector(".overflow-hidden").addEventListener("click", () => timelapseSelectVideo(v));
                list.appendChild(item);
            });

            if (currentFile && !currentFileStillExists) {
                clearTimelapseVideoPreview("Select a video to play");
            }
            updateTimelapseSelectionUi();
        })
        .catch((err) => console.error("Timelapse load failed:", err));
}

let timelapseTabBtn;

let _timelapseVideoInterval = null;

let snapshotsTabBtn;

let _timelapseSnapshotInterval = null;

export function init() {
    // Load on tab show; auto-refresh every 15 s while active.
    timelapseTabBtn = document.querySelector('button[data-bs-target="#timelapse"]');

    if (timelapseTabBtn) {
        timelapseTabBtn.addEventListener("shown.bs.tab", function () {
            loadPrinterRuntimeState().catch(function (err) {
                console.warn("Failed to refresh timelapse runtime state", err);
            });
            loadTimelapses();
            if (!_timelapseVideoInterval) {
                _timelapseVideoInterval = setInterval(whenVisible(function () {
                    loadTimelapses();
                }), 15000);
            }
        });
        timelapseTabBtn.addEventListener("hidden.bs.tab", function () {
            if (_timelapseVideoInterval) {
                clearInterval(_timelapseVideoInterval);
                _timelapseVideoInterval = null;
            }
        });
    }

    snapshotsTabBtn = document.querySelector('button[data-bs-target="#snapshots"]');

    if (snapshotsTabBtn) {
        snapshotsTabBtn.addEventListener("shown.bs.tab", function () {
            loadPrinterRuntimeState().catch(function (err) {
                console.warn("Failed to refresh snapshot runtime state", err);
            });
            loadTimelapseSnapshots();
            if (!_timelapseSnapshotInterval) {
                _timelapseSnapshotInterval = setInterval(whenVisible(function () {
                    loadTimelapseSnapshots();
                }), 15000);
            }
        });
        snapshotsTabBtn.addEventListener("hidden.bs.tab", function () {
            if (_timelapseSnapshotInterval) {
                clearInterval(_timelapseSnapshotInterval);
                _timelapseSnapshotInterval = null;
            }
        });
    }

    $("#timelapse-action-start").on("click", async function () {
        const btn = $(this);
        const fileName = String(_timelapseRuntime.promptFilename || "this print").trim() || "this print";
        btn.prop("disabled", true);
        try {
            await sendTimelapseCurrentAction("/api/timelapse/current/start", `Timelapse started for ${fileName}.`);
            loadTimelapseSnapshots();
        } catch (err) {
            flash_message(`Timelapse start failed: ${err.message || err}`, "danger", 6000);
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#timelapse-control-start").on("click", async function () {
        const btn = $(this);
        const fileName = String(_timelapseRuntime.promptFilename || "this print").trim() || "this print";
        btn.prop("disabled", true);
        try {
            await sendTimelapseCurrentAction("/api/timelapse/current/start", `Timelapse started for ${fileName}.`);
            loadTimelapseSnapshots();
        } catch (err) {
            flash_message(`Timelapse start failed: ${err.message || err}`, "danger", 6000);
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#timelapse-control-pause").on("click", async function () {
        const btn = $(this);
        btn.prop("disabled", true);
        try {
            await sendTimelapseCurrentAction("/api/timelapse/current/pause", "Timelapse paused.");
        } catch (err) {
            flash_message(`Timelapse pause failed: ${err.message || err}`, "danger", 6000);
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#timelapse-control-resume").on("click", async function () {
        const btn = $(this);
        btn.prop("disabled", true);
        try {
            await sendTimelapseCurrentAction("/api/timelapse/current/resume", "Timelapse resumed.");
        } catch (err) {
            flash_message(`Timelapse resume failed: ${err.message || err}`, "danger", 6000);
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#timelapse-control-stop").on("click", async function () {
        const btn = $(this);
        if (!confirm("Stop timelapse capture for the current print?")) return;
        btn.prop("disabled", true);
        try {
            await sendTimelapseCurrentAction("/api/timelapse/current/stop", "Timelapse stopped.");
            loadTimelapseSnapshots();
            loadTimelapses();
        } catch (err) {
            flash_message(`Timelapse stop failed: ${err.message || err}`, "danger", 6000);
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#timelapse-action-dismiss").on("click", async function () {
        const btn = $(this);
        btn.prop("disabled", true);
        try {
            await sendTimelapseCurrentAction("/api/timelapse/current/dismiss", "Pending timelapse capture dismissed.");
            loadTimelapseSnapshots();
        } catch (err) {
            flash_message(`Dismiss failed: ${err.message || err}`, "danger", 6000);
        } finally {
            btn.prop("disabled", false);
        }
    });

    $("#timelapse-snapshot-collection").on("change", function () {
        _timelapseSelectedCollectionId = this.value || null;
        _timelapseSelectedFrameName = null;
        renderTimelapseSnapshots();
    });

    $("#timelapse-snapshot-select").on("change", function () {
        if (!_timelapseSelectedCollectionId) return;
        timelapseSelectSnapshot(_timelapseSelectedCollectionId, this.value || "");
    });

    $("#timelapse-snapshot-delete").on("click", async function () {
        const btn = $(this);
        const mode = String(btn.data("mode") || "frame");
        const collectionId = btn.data("collection");
        const filename = btn.data("file");
        const collection = getTimelapseSnapshotCollection(collectionId);
        if (!collectionId || !collection) return;

        let requestUrl = null;
        let successMessage = null;
        let confirmMessage = null;

        if (mode === "collection") {
            confirmMessage = `Discard paused capture ${collection.label || collection.id}?`;
            requestUrl = withActivePrinterQuery(`/api/timelapse-snapshot/${encodeURIComponent(collectionId)}`);
            successMessage = `Discarded paused capture ${collection.label || collection.id}.`;
        } else {
            if (!filename || !collection.allow_delete) {
                return;
            }
            confirmMessage = `Delete snapshot ${filename}?`;
            requestUrl = withActivePrinterQuery(
                `/api/timelapse-snapshot/${encodeURIComponent(collectionId)}/${encodeURIComponent(filename)}`,
            );
            successMessage = `Deleted snapshot ${filename}.`;
        }

        if (!confirm(confirmMessage)) return;
        btn.prop("disabled", true);
        try {
            const resp = await fetch(requestUrl, { method: "DELETE" });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) {
                throw new Error(data.error || `HTTP ${resp.status}`);
            }
            flash_message(successMessage, "success", 4000);
            await loadTimelapseSnapshots();
        } catch (err) {
            flash_message(`Snapshot delete failed: ${err.message || err}`, "danger", 6000);
        } finally {
            btn.prop("disabled", false);
        }
    });

    $(document).on("change", ".timelapse-select-checkbox", function () {
        const file = $(this).attr("data-file") || $(this).data("file");
        if (!file) {
            return;
        }
        if ($(this).prop("checked")) {
            selectedTimelapseFiles.add(file);
        } else {
            selectedTimelapseFiles.delete(file);
        }
        updateTimelapseSelectionUi();
    });

    $("#timelapse-select-all").on("change", function () {
        const checked = $(this).prop("checked");
        $(".timelapse-select-checkbox").each(function () {
            const checkbox = $(this);
            const file = checkbox.attr("data-file") || checkbox.data("file");
            if (!file) {
                return;
            }
            checkbox.prop("checked", checked);
            if (checked) {
                selectedTimelapseFiles.add(file);
            } else {
                selectedTimelapseFiles.delete(file);
            }
        });
        updateTimelapseSelectionUi();
    });

    $("#timelapse-delete-selected").on("click", async function () {
        const files = Array.from(selectedTimelapseFiles);
        if (!files.length) {
            flash_message("Select one or more timelapse videos first.", "warning");
            return;
        }
        if (!confirm(`Delete ${files.length} selected timelapse video${files.length === 1 ? "" : "s"}?`)) {
            return;
        }
        const btn = $(this);
        btn.prop("disabled", true);
        const failures = [];
        let deleted = 0;
        try {
            for (const file of files) {
                try {
                    await deleteTimelapseFile(file);
                    deleted += 1;
                } catch (err) {
                    failures.push(`${file}: ${err.message || err}`);
                }
            }
            await loadTimelapses();
            await loadTimelapseSnapshots();
            if (deleted > 0) {
                flash_message(`Deleted ${deleted} timelapse video${deleted === 1 ? "" : "s"}.`, "success", 4000);
            }
            if (failures.length) {
                flash_message(`Some timelapse videos could not be deleted: ${failures.join("; ")}`, "danger", 8000);
            }
        } finally {
            btn.prop("disabled", false);
            updateTimelapseSelectionUi();
        }
    });

    // Delete timelapse (list button or player delete button)
    $(document).on("click", ".timelapse-delete", async function () {
        const btn = $(this);
        const file = btn.attr("data-file") || btn.data("file");
        if (!file || !confirm(`Delete timelapse ${file}?`)) return;
        btn.prop("disabled", true);
        try {
            await deleteTimelapseFile(file);
            flash_message(`Deleted timelapse ${file}.`, "success", 4000);
            await loadTimelapses();
            await loadTimelapseSnapshots();
        } catch (err) {
            flash_message(`Timelapse delete failed: ${err.message || err}`, "danger", 6000);
        } finally {
            btn.prop("disabled", false);
            updateTimelapseSelectionUi();
        }
    });
}
