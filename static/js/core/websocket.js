// AutoWebSocket: a WebSocket wrapper that authenticates and reconnects.
import { setConnectionBadge } from "../tabs/home.js";

export class AutoWebSocket {
    constructor({
        name,
        url,
        badge = null,
        open = null,
        opened = null,
        close = null,
        error = null,
        message = null,
        binary = false,
        reconnect = 1000,
    }) {
        this.name = name;
        this.url = url;
        this.badge = badge;
        this.reconnect = reconnect;
        this.open = open;
        this.opened = opened;
        this.close = close;
        this.error = error;
        this.message = message;
        this.binary = binary;
        this.ws = null;
        this.is_open = false;
        this.autoReconnect = reconnect !== false;
    }

    _open() {
        setConnectionBadge(this.badge, "warning");
        if (this.open) this.open(this.ws);
    }

    _close() {
        setConnectionBadge(this.badge, "danger");
        console.log(`${this.name} close`);
        this.is_open = false;
        const old = this.ws;
        this.ws = null;
        if (this.autoReconnect) {
            setTimeout(() => this.connect(), this.reconnect);
        }
        if (this.close) this.close(old);
    }

    _error() {
        console.log(`${this.name} error`);
        const old = this.ws;
        this.ws = null;
        this.is_open = false;
        try {
            if (old) {
                old.close();
            }
        } catch (_) {}
        if (this.error) this.error(old);
    }

    _message(event) {
        // Check for server-side auth rejection before processing. Only
        // needed on the first message: a rejection closes the socket
        // immediately, so once we're open this can't happen anymore.
        if (!this.is_open && typeof event.data === "string") {
            try {
                const parsed = JSON.parse(event.data);
                if (parsed.error === "unauthorized") {
                    console.warn(`${this.name}: server rejected connection (unauthorized)`);
                    this.autoReconnect = false;
                    if (this.ws) this.ws.close();
                    return;
                }
            } catch (_) {
                // Not JSON — continue to normal message handling
            }
        }
        if (!this.is_open) {
            setConnectionBadge(this.badge, "success");
            this.is_open = true;
            if (this.opened) this.opened(event);
        }
        if (this.message) this.message(event);
    }

    connect() {
        if (this.reconnect !== false && !this.autoReconnect) {
            return;
        }
        if (this.ws) {
            return;
        }
        var ws = (this.ws = new WebSocket(this.url));
        if (this.binary) ws.binaryType = "arraybuffer";
        ws.addEventListener("open", this._open.bind(this));
        ws.addEventListener("close", this._close.bind(this));
        ws.addEventListener("error", this._error.bind(this));
        ws.addEventListener("message", this._message.bind(this));
    }
}
