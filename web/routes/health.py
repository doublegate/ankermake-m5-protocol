"""Monitoring routes (T-07.2-02): readiness details and Prometheus metrics.

The public liveness probe ``GET /api/health`` stays in ``routes/config.py``. These two need the
API key when one is set (web/auth.py): ``/api/health/details`` like every non-public ``/api/``
read, ``/metrics`` through ``auth._PROTECTED_NON_API_PATHS``.
"""

from flask import Blueprint, Response, jsonify

import web.health

bp = Blueprint("health", __name__)


@bp.get("/api/health/details")
def app_api_health_details():
    """Readiness: 200 when configured and running, 503 when not configured or stopping."""
    report, status = web.health.collect()
    return jsonify(report), status


@bp.get("/metrics")
def app_metrics():
    """Prometheus text exposition format 0.0.4."""
    return Response(web.health.metrics(), content_type=web.health.CONTENT_TYPE)
