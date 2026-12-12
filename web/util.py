import logging
import secrets

from flask import flash, redirect
from werkzeug.wrappers import Response

log = logging.getLogger("web")


def flash_redirect(path: str, message: str | None = None, category: str = "info") -> Response:
    """
    Flashes a message and redirects the user to the specified path.

    Args:
        - path (str): A string representing the path to redirect the user to.
        - message (str | None): An optional string message to flash to the user.
        - category (str): A string representing the category of the flashed message.
            Possible values are "info" (default), "danger", "warning", "success".

    Raises:
        - ValueError: If the path parameter is not provided.

    Returns:
        - A Flask redirect object.
    """
    if not path:
        raise ValueError("Redirect path is required")

    if message:
        flash(message, category)

    return redirect(path)


def _internal_error(exc, context="Internal error"):
    """Log ``exc`` with a reference id and return a generic 500 body (SEC-17).

    Exception text can carry file paths and library internals; the client gets the context
    and the reference, the log gets the details.
    """
    ref = secrets.token_hex(4)
    log.error("%s [ref %s]: %s", context, ref, exc, exc_info=exc)
    return {"error": f"{context} (ref {ref}); see the server log."}, 500
