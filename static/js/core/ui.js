// Page-wide UI helpers: flash messages, clipboard buttons, auto-closing alerts.
import { _activeStickyAlerts } from "../tabs/home.js";

let popupModal;

export function flash_message(message, category = "info", timeout = 7500, options = {}) {
    const messages = $("#messages");
    if (!messages.length) {
        console.log(`[${category}] ${message}`);
        return;
    }
    const sticky = timeout === 0 || options.sticky === true;
    const stickyKey = sticky ? String(options.key || "") : "";
    if (stickyKey && _activeStickyAlerts.has(stickyKey)) {
        return;
    }
    const alert = $("<div>");
    alert.addClass(`alert alert-${category} alert-dismissible fade show`);
    alert.attr("role", "alert");
    if (!sticky) {
        alert.attr("data-timeout", timeout);
    } else if (stickyKey) {
        _activeStickyAlerts.add(stickyKey);
        alert.attr("data-sticky-key", stickyKey);
    }

    const body = $("<div>");
    body.addClass("d-flex align-items-center justify-content-between gap-3");

    const messageText = $("<div>");
    messageText.addClass("flex-grow-1");
    messageText.text(String(message || ""));
    body.append(messageText);

    if (sticky) {
        const ackBtn = $("<button>");
        ackBtn.attr("type", "button");
        ackBtn.addClass("btn btn-sm btn-light flex-shrink-0");
        ackBtn.attr("data-bs-dismiss", "alert");
        ackBtn.text("OK");
        body.append(ackBtn);
    } else {
        const closeBtn = $("<button>");
        closeBtn.attr("type", "button");
        closeBtn.addClass("btn-close btn-sm btn-close-white flex-shrink-0");
        closeBtn.attr("data-bs-dismiss", "alert");
        closeBtn.attr("aria-label", "Close");
        body.append(closeBtn);
    }

    alert.append(body);
    messages.append(alert);

    const bsalert = new bootstrap.Alert(alert[0]);
    if (stickyKey) {
        alert.on("closed.bs.alert", function () {
            _activeStickyAlerts.delete(stickyKey);
        });
    }
    if (!sticky && timeout > 0) {
        setTimeout(() => {
            bsalert.close();
        }, timeout);
    }
}

export function init() {
    /**
     * Redirect page when modal dialog is shown
     */
    popupModal = document.getElementById("popupModal");

    if (popupModal) {
        popupModal.addEventListener("shown.bs.modal", function (e) {
            window.location.href = $("#reload").data("href");
        });
    }

    /**
     * On click of an element with attribute "data-clipboard-src", updates clipboard with text from that element
     */
    if (navigator.clipboard) {
        /* Clipboard support present: link clipboard icons to source object */
        $("[data-clipboard-src]").each(function (i, elm) {
            $(elm).on("click", function () {
                const src = $(elm).attr("data-clipboard-src");
                if (!/^#[A-Za-z][A-Za-z0-9_:.~-]*$/.test(src || "")) {
                    console.warn("Ignored invalid clipboard source");
                    return;
                }
                const source = document.getElementById(src.slice(1));
                if (!source) {
                    console.warn("Clipboard source not found");
                    return;
                }
                const value = source.textContent || "";
                navigator.clipboard.writeText(value);
                console.log("Copied value to clipboard");
            });
        });
    } else {
        /* Clipboard support missing: remove clipboard icons to minimize confusion */
        $("[data-clipboard-src]").remove();
    }

    /**
     * Initializes bootstrap alerts and sets a timeout for when they should automatically close
     */
    $(".alert").each(function (i, alert) {
        var bsalert = new bootstrap.Alert(alert);
        setTimeout(() => {
            bsalert.close();
        }, +alert.getAttribute("data-timeout"));
    });
}
