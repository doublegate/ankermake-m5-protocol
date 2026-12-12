// Active-printer selection: the printer index query helpers and the navbar printer selector.
import { apiFetch } from "./http.js";

export function getActivePrinterIndex() {
    const raw = document.body ? document.body.dataset.activePrinterIndex : null;
    const parsed = Number(raw);
    if (Number.isFinite(parsed)) {
        return parsed;
    }
    return 0;
}

export function withActivePrinterQuery(url) {
    const activePrinterIndex = String(getActivePrinterIndex());
    try {
        const resolved = new URL(url, window.location.origin);
        resolved.searchParams.set("printer_index", activePrinterIndex);
        if (resolved.origin === window.location.origin) {
            return `${resolved.pathname}${resolved.search}${resolved.hash}`;
        }
        return resolved.toString();
    } catch (_err) {
        const separator = String(url).includes("?") ? "&" : "?";
        return `${url}${separator}printer_index=${encodeURIComponent(activePrinterIndex)}`;
    }
}

export function withPrinterQuery(url, printerIndex) {
    const parsedPrinterIndex = Number(printerIndex);
    if (!Number.isFinite(parsedPrinterIndex)) {
        return withActivePrinterQuery(url);
    }
    try {
        const resolved = new URL(url, window.location.origin);
        resolved.searchParams.set("printer_index", String(parsedPrinterIndex));
        if (resolved.origin === window.location.origin) {
            return `${resolved.pathname}${resolved.search}${resolved.hash}`;
        }
        return resolved.toString();
    } catch (_err) {
        const separator = String(url).includes("?") ? "&" : "?";
        return `${url}${separator}printer_index=${encodeURIComponent(parsedPrinterIndex)}`;
    }
}

export function init() {
    // Printer selector — switch active printer from the navbar dropdown
    document.querySelectorAll("#printer-selector .dropdown-item").forEach(function (item) {
        item.addEventListener("click", function (e) {
            e.preventDefault();
            var newIndex = parseInt(this.getAttribute("data-printer-index"), 10);
            // Skip if already active or if the device is unsupported (disabled item)
            if (isNaN(newIndex) || this.classList.contains("active") || this.classList.contains("disabled")) return;

            if (!confirm("Switch printer? Camera / PPPP connections may reconnect.")) return;

            apiFetch("/api/printers/active", { method: "POST", json: { index: newIndex } })
                .then(function (r) {
                    if (r.error) {
                        alert("Failed to switch printer: " + r.error);
                        return;
                    }
                    // Reload shortly so the UI reconnects to the selected printer.
                    setTimeout(function () {
                        window.location.reload();
                    }, 1000);
                })
                .catch(function (err) {
                    alert("Failed to switch printer: " + err);
                });
        });
    });
}
