// Active-printer selection: the printer index query helpers and the navbar printer selector.
import { httpErrorMessage } from "./util.js";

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

            fetch("/api/printers/active", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ index: newIndex }),
            })
                .then(function (resp) {
                    return resp
                        .json()
                        .catch(function () {
                            return {};
                        })
                        .then(function (data) {
                            return { ok: resp.ok, resp: resp, data: data };
                        });
                })
                .then(function (r) {
                    if (!r.ok) {
                        alert("Failed to switch printer: " + httpErrorMessage(r.resp, r.data));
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
