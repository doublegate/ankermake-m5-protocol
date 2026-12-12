"""Pin the web app's routes and request hooks while web/__init__.py is split into blueprints.

The snapshot in tests/data/route_inventory.json lists every URL rule (path, endpoint, methods,
websocket flag) and the order of the app-wide request hooks. A refactor that moves code must
leave it unchanged except for endpoint names, which gain a blueprint prefix when a route moves
into a blueprint (and then every url_for() caller and template is updated in the same change).
Hook order is security-relevant: the host, origin and API-key checks run in a fixed sequence.

After an intended change, regenerate the snapshot and review the diff:

    ANKERCTL_UPDATE_ROUTE_INVENTORY=1 python -m pytest tests/test_route_inventory.py
"""

import json
import os
from pathlib import Path

import web

SNAPSHOT = Path(__file__).parent / "data" / "route_inventory.json"
_IMPLICIT_METHODS = {"HEAD", "OPTIONS"}


def _name(func):
    return getattr(func, "__name__", repr(func))


def route_inventory(app):
    """The app's URL rules and app-wide hooks as plain, deterministically ordered data."""
    rules = sorted(
        (
            {
                "rule": rule.rule,
                "endpoint": rule.endpoint,
                "methods": sorted(set(rule.methods or ()) - _IMPLICIT_METHODS),
                "websocket": bool(getattr(rule, "websocket", False)),
            }
            for rule in app.url_map.iter_rules()
        ),
        key=lambda item: (item["rule"], item["methods"], item["endpoint"]),
    )
    error_handlers = []
    for blueprint, by_code in app.error_handler_spec.items():
        for code, by_class in by_code.items():
            for exc_class, handler in by_class.items():
                error_handlers.append(
                    {
                        "blueprint": blueprint,
                        "code": code,
                        "exception": exc_class.__name__,
                        "handler": _name(handler),
                    }
                )
    error_handlers.sort(key=lambda item: (str(item["blueprint"]), str(item["code"]), item["exception"]))

    def hooks(registry):
        return {str(key): [_name(func) for func in funcs] for key, funcs in sorted(registry.items(), key=str)}

    return {
        "rules": rules,
        "before_request": hooks(app.before_request_funcs),
        "after_request": hooks(app.after_request_funcs),
        "teardown_request": hooks(app.teardown_request_funcs),
        "context_processors": hooks(app.template_context_processors),
        "error_handlers": error_handlers,
    }


def test_route_inventory_is_unchanged():
    current = route_inventory(web.app)
    if os.environ.get("ANKERCTL_UPDATE_ROUTE_INVENTORY") == "1":
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert current == expected, (
        "The web app's routes or request hooks changed. If that is intended, regenerate "
        "tests/data/route_inventory.json (see this module's docstring) and review the diff."
    )


def test_route_inventory_covers_every_rule():
    """The snapshot is not vacuous: it holds the HTTP API, the page and the websockets."""
    inventory = route_inventory(web.app)
    paths = {item["rule"] for item in inventory["rules"]}
    assert {"/", "/api/version", "/api/files/local", "/ws/mqtt", "/video"} <= paths
    assert any(item["websocket"] for item in inventory["rules"])
    assert inventory["before_request"]["None"], "the app-wide request checks are missing"
