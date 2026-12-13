// Setup -> OctoPrint Apps: the pairing window, pending app-key requests, and the application keys
// of the OctoPrint-compatible API (ADR 0014). Everything is built with DOM APIs and textContent:
// application names and User-Agents come from the network, and the CSP allows no inline handlers.
import { apiFetch } from "../core/http.js";
import { flash_message } from "../core/ui.js";

const POLL_MS = 2000;
const SCOPE_LABELS = { read: "Read", files: "Files", control: "Control" };

let pollTimer = null;
let lastState = null;
// The approver's scope choice per pending request (by user token), kept across the 2 s refreshes
// that rebuild the cards.
const chosenScopes = new Map();

/** The scopes a pending request's checkboxes show: the approver's choice if any, else the defaults. */
export function scopesFor(saved, userToken, defaults) {
    const scopes = saved.has(userToken) ? saved.get(userToken) : defaults;
    return ["read", ...scopes.filter((scope) => scope !== "read")];
}

function el(tag, { text, className, attrs } = {}) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    for (const [name, value] of Object.entries(attrs || {})) node.setAttribute(name, value);
    return node;
}

function formatTime(epochSeconds) {
    return epochSeconds ? new Date(epochSeconds * 1000).toLocaleString() : "never";
}

function scopeCheckbox(id, scope, checked, disabled) {
    const wrap = el("div", { className: "form-check form-check-inline" });
    const input = el("input", { className: "form-check-input", attrs: { type: "checkbox", id, value: scope } });
    input.checked = checked;
    input.disabled = disabled;
    wrap.append(input, el("label", { className: "form-check-label", text: SCOPE_LABELS[scope], attrs: { for: id } }));
    return wrap;
}

function renderPending(pairing, defaults) {
    const box = document.getElementById("octoprint-pairing-pending");
    box.replaceChildren();
    const live = new Set(pairing.pending.map((req) => req.user_token));
    for (const token of [...chosenScopes.keys()]) if (!live.has(token)) chosenScopes.delete(token);
    pairing.pending.forEach((req, index) => {
        const card = el("div", { className: "border rounded p-2 vstack gap-2" });
        const who = el("div");
        who.append(el("strong", { text: req.app }));
        who.append(document.createTextNode(` from ${req.address || "unknown address"}`));
        if (req.user) who.append(document.createTextNode(` (user ${req.user})`));
        card.append(who);
        card.append(el("div", { className: "small text-body-secondary text-break", text: req.user_agent || "" }));
        const scopes = el("div");
        const shown = scopesFor(chosenScopes, req.user_token, defaults);
        for (const scope of ["read", "files", "control"]) {
            const id = `octoprint-pending-${index}-${scope}`;
            scopes.append(scopeCheckbox(id, scope, shown.includes(scope), scope === "read"));
        }
        scopes.addEventListener("change", () => {
            chosenScopes.set(req.user_token, [...scopes.querySelectorAll("input:checked")].map((input) => input.value));
        });
        card.append(scopes);
        const buttons = el("div", { className: "d-flex gap-2" });
        const approve = el("button", { className: "btn btn-success btn-sm", text: "Approve", attrs: { type: "button" } });
        const deny = el("button", { className: "btn btn-outline-danger btn-sm", text: "Deny", attrs: { type: "button" } });
        approve.addEventListener("click", () => {
            const chosen = [...scopes.querySelectorAll("input:checked")].map((input) => input.value);
            decide(req.user_token, true, chosen);
        });
        deny.addEventListener("click", () => decide(req.user_token, false, []));
        buttons.append(approve, deny);
        card.append(buttons);
        box.append(card);
    });
}

function renderKeys(keys) {
    const body = document.getElementById("octoprint-keys-body");
    body.replaceChildren();
    document.getElementById("octoprint-keys-empty").classList.toggle("d-none", keys.length > 0);
    for (const key of keys) {
        const row = el("tr");
        row.append(el("td", { text: key.name }));
        row.append(el("td", { text: key.scopes.map((s) => SCOPE_LABELS[s] || s).join(", ") }));
        row.append(el("td", { text: formatTime(key.created) }));
        row.append(el("td", { text: formatTime(key.last_used) }));
        row.append(el("td", { text: key.last_address || "" }));
        const cell = el("td", { className: "text-end" });
        const revoke = el("button", { className: "btn btn-outline-danger btn-sm", text: "Revoke", attrs: { type: "button" } });
        revoke.addEventListener("click", () => revokeKey(key));
        cell.append(revoke);
        row.append(cell);
        body.append(row);
    }
}

export function pairingStatusText(pairing) {
    if (!pairing.open) return "Pairing is closed.";
    const minutes = Math.floor(pairing.expires_in / 60);
    const seconds = String(pairing.expires_in % 60).padStart(2, "0");
    return pairing.pending.length
        ? `Pairing is open (${minutes}:${seconds} left). Approve or deny the request below.`
        : `Pairing is open (${minutes}:${seconds} left). Start the app's request now.`;
}

function renderPairing(pairing) {
    document.getElementById("octoprint-pairing-open").classList.toggle("d-none", pairing.open);
    document.getElementById("octoprint-pairing-close").classList.toggle("d-none", !pairing.open);
    document.getElementById("octoprint-pairing-status").textContent = pairingStatusText(pairing);
}

async function refresh() {
    const { data, error } = await apiFetch("/api/octoprint/appkeys");
    if (error) {
        lastState = null;
        return;
    }
    lastState = data;
    renderPairing(data.pairing);
    renderPending(data.pairing, data.default_scopes || ["read", "files"]);
    renderKeys(data.keys);
    schedule();
}

function paneVisible() {
    const pane = document.getElementById("setup-octoprint-pane");
    return Boolean(pane && pane.classList.contains("active") && !document.hidden);
}

function schedule() {
    clearTimeout(pollTimer);
    pollTimer = null;
    if (lastState && lastState.pairing.open && paneVisible()) {
        pollTimer = setTimeout(refresh, POLL_MS);
    }
}

async function decide(userToken, approve, scopes) {
    const { error } = await apiFetch(`/plugin/appkeys/decision/${encodeURIComponent(userToken)}`, {
        method: "POST",
        json: { decision: approve, scopes },
    });
    if (error) {
        flash_message(`Could not record the decision: ${error}`, "danger");
    } else {
        flash_message(approve ? "Approved: the app receives its key on its next check." : "Request denied.", "success");
    }
    refresh();
}

async function revokeKey(key) {
    if (!window.confirm(`Revoke the application key for "${key.name}"? The app loses access at once.`)) return;
    const { error } = await apiFetch(`/api/octoprint/appkeys/${encodeURIComponent(key.id)}`, { method: "DELETE" });
    if (error) flash_message(`Could not revoke the key: ${error}`, "danger");
    refresh();
}

async function setPairing(open) {
    const { error } = await apiFetch("/api/octoprint/pairing", { method: open ? "POST" : "DELETE" });
    if (error) flash_message(`Pairing: ${error}`, "danger");
    refresh();
}

async function createKey(event) {
    event.preventDefault();
    const name = document.getElementById("octoprint-key-name").value.trim();
    const scopes = ["read"];
    for (const id of ["octoprint-key-scope-files", "octoprint-key-scope-control"]) {
        const box = document.getElementById(id);
        if (box.checked) scopes.push(box.value);
    }
    const { data, error } = await apiFetch("/api/octoprint/appkeys", { method: "POST", json: { name, scopes } });
    if (error) {
        flash_message(`Could not create the key: ${error}`, "danger");
        return;
    }
    document.getElementById("octoprint-key-value").value = data.key;
    document.getElementById("octoprint-key-created").classList.remove("d-none");
    document.getElementById("octoprint-key-name").value = "";
    refresh();
}

function showPaneFromHash() {
    // The auth_dialog link of the app-key flow (/plugin/appkeys/auth/...) lands on /#octoprint-apps.
    if (window.location.hash !== "#octoprint-apps") return;
    for (const id of ["setup-tab", "setup-octoprint-tab"]) {
        const tab = document.getElementById(id);
        if (tab && window.bootstrap) window.bootstrap.Tab.getOrCreateInstance(tab).show();
    }
}

export function init() {
    const pane = document.getElementById("setup-octoprint-pane");
    if (!pane) return;
    document.getElementById("octoprint-pairing-open").addEventListener("click", () => setPairing(true));
    document.getElementById("octoprint-pairing-close").addEventListener("click", () => setPairing(false));
    document.getElementById("octoprint-key-form").addEventListener("submit", createKey);
    document.getElementById("octoprint-key-copy").addEventListener("click", async () => {
        const value = document.getElementById("octoprint-key-value").value;
        try {
            await navigator.clipboard.writeText(value);
            flash_message("Key copied.", "success");
        } catch {
            document.getElementById("octoprint-key-value").select();
        }
    });
    document.getElementById("setup-octoprint-tab").addEventListener("shown.bs.tab", refresh);
    document.addEventListener("visibilitychange", () => (document.hidden ? schedule() : paneVisible() && refresh()));
    showPaneFromHash();
}
