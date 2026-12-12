// The one fetch() wrapper of the web UI (QUAL-08, T-06.1-04). Every request to the server goes
// through apiFetch(), so the body encoding, the JSON parsing and the error message live in one
// place instead of being hand-rolled at each call site.
import { httpErrorMessage } from "./util.js";

/**
 * Send a request and read its answer once.
 *
 * Options (everything else goes to fetch() unchanged: method, headers, body, cache, ...):
 * - `json`: a value to send as the JSON body, with `Content-Type: application/json`.
 * - `parse`: how to read the answer into `data`:
 *   - `"json"` (default): the parsed body, or `{}` when it is not JSON (a proxy's HTML error page);
 *     with `strict: true` a 2xx answer must be JSON, and with `strict: "always"` any answer:
 *     the promise rejects when it is not (as resp.json() does), for callers that treat that as
 *     a failure;
 *   - `"text"`: the body text;
 *   - `"blob"`: the body as a Blob for a 2xx answer, otherwise parsed like `"json"` so the
 *     server's error is available;
 *   - `"none"`: the body is left unread (`data` is null) for callers that read it themselves.
 *
 * Resolves to `{ resp, data, error }`. `error` is null for a 2xx answer, otherwise the server's
 * JSON `error` or "HTTP <status>" (httpErrorMessage: never the empty HTTP/2 statusText). A
 * network failure rejects, as fetch() does.
 */
export async function apiFetch(url, options = {}) {
    const { json, parse = "json", strict = false, ...init } = options;
    if (json !== undefined) {
        init.headers = { "Content-Type": "application/json", ...init.headers };
        init.body = JSON.stringify(json);
    }
    const resp = await fetch(url, init);
    let data = null;
    if (parse === "text") {
        data = await resp.text();
    } else if (parse === "blob" && resp.ok) {
        data = await resp.blob();
    } else if (parse === "json" && (strict === "always" || (strict && resp.ok))) {
        data = await resp.json();
    } else if (parse !== "none") {
        data = await resp.json().catch(() => ({}));
    }
    return { resp, data, error: resp.ok ? null : httpErrorMessage(resp, data) };
}
