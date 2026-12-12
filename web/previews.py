"""Print preview images: fetch a remote preview with size and type checks, remember previews the
cloud no longer serves, and proxy them to the browser. Used by the file and history routes.
"""

import logging
import threading

from flask import Response, jsonify

log = logging.getLogger("web")


_PREVIEW_MAX_BYTES = 5 * 1024 * 1024


def _sniff_image_type(data):
    """Return the image MIME type from magic bytes, or None for anything else."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class PreviewGone(RuntimeError):
    """The remote answered that the preview image no longer exists (expired or removed)."""


# Preview URLs the remote answered 403/404/410 for: cloud preview links expire, so they are
# not fetched again (and not logged again) while ankerctl runs. Bounded, oldest dropped first.
_GONE_PREVIEW_MAX = 1024


_GONE_PREVIEW_URLS: dict[str, bool] = {}


_GONE_PREVIEW_LOCK = threading.Lock()


def _remember_gone_preview(url):
    with _GONE_PREVIEW_LOCK:
        _GONE_PREVIEW_URLS[url] = True
        while len(_GONE_PREVIEW_URLS) > _GONE_PREVIEW_MAX:
            _GONE_PREVIEW_URLS.pop(next(iter(_GONE_PREVIEW_URLS)))


def _fetch_remote_image(preview_url, timeout=10.0):
    from urllib.error import HTTPError, URLError
    from urllib.request import Request, build_opener

    from web.lib.outbound import BlockedURL, ValidatingRedirectHandler, check_untrusted_url

    preview_url = str(preview_url or "").strip()
    try:
        # The preview URL comes from printer MQTT payloads: public http(s) targets only, and
        # every redirect hop is re-checked (SEC-03).
        check_untrusted_url(preview_url)
    except BlockedURL as exc:
        raise ValueError(f"Invalid preview URL: {exc}") from exc

    request_obj = Request(preview_url, headers={"User-Agent": "ankerctl"})  # noqa: S310 -- URL checked by check_untrusted_url (http/https only), redirects re-checked
    opener = build_opener(ValidatingRedirectHandler(check_untrusted_url))
    try:
        with opener.open(request_obj, timeout=timeout) as remote:
            data = remote.read(_PREVIEW_MAX_BYTES + 1)
    except HTTPError as exc:
        if exc.code in (403, 404, 410):
            raise PreviewGone(f"Preview image is no longer available (HTTP {exc.code})") from exc
        raise RuntimeError(f"Preview image request failed with HTTP {exc.code}") from exc
    except URLError as exc:
        raise RuntimeError(f"Preview image request failed: {exc.reason}") from exc
    except BlockedURL as exc:
        raise RuntimeError(f"Preview image redirect refused: {exc}") from exc
    if len(data) > _PREVIEW_MAX_BYTES:
        raise RuntimeError("Preview image is too large")
    # The type comes from the bytes, never from the remote's Content-Type header: an upstream
    # answering text/html or image/svg+xml must not get script run on this origin (SEC-01).
    content_type = _sniff_image_type(data)
    if content_type is None:
        raise RuntimeError("Preview is not a PNG, JPEG, GIF or WebP image")
    return data, content_type


def _preview_gone_response():
    response = jsonify({"error": "Preview image is no longer available"})
    response.status_code = 404
    # Server-side memory only: a stored file can later get a fresh preview link under the
    # same local thumbnail URL, so the browser must not cache the miss.
    response.headers["Cache-Control"] = "private, no-cache"
    return response


def _proxy_preview_image_response(preview_url):
    key = str(preview_url or "").strip()
    with _GONE_PREVIEW_LOCK:
        gone = key in _GONE_PREVIEW_URLS
    if gone:
        return _preview_gone_response()
    try:
        data, content_type = _fetch_remote_image(preview_url)
    except ValueError as exc:
        return {"error": str(exc)}, 400
    except PreviewGone as exc:
        # Cloud preview links expire; the URL is not logged (it carries a signature).
        log.info("Preview image no longer available upstream: %s", exc)
        _remember_gone_preview(key)
        return _preview_gone_response()
    except RuntimeError as exc:
        return {"error": str(exc)}, 502

    response = Response(data, mimetype=content_type)
    response.headers["Cache-Control"] = "private, max-age=600"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response
